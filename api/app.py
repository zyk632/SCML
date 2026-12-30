"""管理页面的薄 API（FastAPI）。

## 定位（Kimi 需求 §16.1 的 B 方案）

**只做三件事**：把已经存在的 CLI 能力包成 HTTP、统一错误与分页、生成 OpenAPI。

- **读**：直接调 store / 服务状态（不经过子进程，快且不需要解析文本）；
- **写**：**只能**走 `service.ops.OpsRunner`（白名单 + 幂等 + dry-run + 台账）；
- **不放行任意命令**：页面无法通过这个 API 执行任何未注册的操作。

## 安全默认值

- 默认只监听 `127.0.0.1`（见 `api/server.py`）；
- 设了 `SCML_API_TOKEN` 就必须带 `Authorization: Bearer <token>`（`/health` 除外）；
- 错误统一 `{"error": {"code", "message", "request_id"}}`，HTTP 状态码同时正确。

## 为什么写操作返回 202 风格的"操作记录"而不是 `{"ok": true}`

因为写操作的结果是**可查询的台账记录**（Kimi §15.4）：页面拿 `operation_id`
就能再查状态、看 before/after，重复点击也不会执行两遍。
"""

from __future__ import annotations

import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from api import logs as api_logs
from api import schemas
from store.ops_store import OpsStore
from store.trace_store import TraceStore

ROOT = Path(__file__).resolve().parent.parent


# 浏览器打开管理台时的"免粘贴"通道：页面本身是同一个来源，
# 服务端在返回 index.html 时顺手种一个 HttpOnly cookie，后续 /api 请求自动带上。
# 这样"启动 → 浏览器自动打开 → 直接能用"，而 API 客户端照旧用 Bearer。
_TOKEN_COOKIE = "scml_token"


def _api_token() -> str:
    """当前生效的 API token（空 = 不鉴权，只允许本机监听）。"""
    return os.environ.get("SCML_API_TOKEN", "").strip()


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _error(request_id: str, code: str, message: str, status: int,
           details: dict[str, Any] | None = None) -> JSONResponse:
    body = schemas.ErrorEnvelope(
        error=schemas.ErrorBody(code=code, message=message,
                                request_id=request_id, details=details)
    )
    return JSONResponse(status_code=status, content=body.model_dump())


# ---------------------------------------------------------------- 路径与依赖
#
# 全部**按请求**取路径（而不是模块级常量）：测试和"多租户"都能改 DATA_DIR，
# 模块级常量会把它们写死。

def _data_dir() -> Path:
    import config

    return Path(getattr(config, "DATA_DIR", ROOT / "data"))


def _tenant_db(tenant: str = "default") -> Path:
    """租户库：`data/users/<tenant>/store.db`。

    ⚠️ 这里曾经写成 `data/<tenant>/store.db`（漏了 `users/`）——
    API 会去读一个不存在的库，返回"没有数据"而不是报错（**假空**）。
    """
    from store.paths import tenant_db

    return tenant_db(tenant)


def _ops() -> tuple[OpsStore, Any]:
    from service.ops import OpsRunner, ops_db_path

    store = OpsStore(ops_db_path())
    return store, OpsRunner(store=store, log=lambda *_: None)


def _decode_cursor(cursor: str | None) -> tuple[str, str] | None:
    """游标 = `时间|id`。返回 None 表示"从头开始"。"""
    if not cursor:
        return None
    head, _, tail = str(cursor).partition("|")
    if not head:
        return None
    return head, tail


def _encode_cursor(row: dict[str, Any], time_key: str, id_key: str) -> str:
    return f"{row.get(time_key) or ''}|{row.get(id_key) or ''}"


def _after_cursor(rows: list[dict[str, Any]], cursor: str | None,
                  time_key: str, id_key: str, limit: int,
                  *, descending: bool = True) -> tuple[list, str | None]:
    """游标过滤 + 取 limit+1 判断有没有下一页（排序键必须稳定）。

    ⚠️ `descending` 不能省：列表如果按升序排（比如用户按 chat_id），
       却用"小于游标"去过滤，就会把第一页原样再返回一遍（踩过：翻页重复）。
    """
    pair = _decode_cursor(cursor)
    if pair is not None:
        cut = pair
        def _key(row) -> tuple[str, str]:
            return (str(row.get(time_key) or ""), str(row.get(id_key) or ""))
        if descending:
            rows = [row for row in rows if _key(row) < cut]
        else:
            rows = [row for row in rows if _key(row) > cut]
    items = rows[:limit]
    next_cursor = None
    if len(rows) > limit and items:
        next_cursor = _encode_cursor(items[-1], time_key, id_key)
    return items, next_cursor


# ---------------------------------------------------------------- app

def create_app() -> FastAPI:
    app = FastAPI(
        title="SCML 管理 API",
        version="1.0.0",
        description="记忆层/服务/写操作的管理接口。读走 store，写只能走 ops 执行器。",
        docs_url="/docs",
        openapi_url="/openapi.json",
    )

    # ---------------------------------------------------- 中间件：request_id + 鉴权
    @app.middleware("http")
    async def _wrap(request: Request, call_next: Callable):
        request_id = request.headers.get("X-Request-Id") or uuid.uuid4().hex[:12]
        token = _api_token()
        path = request.url.path
        if token and path.startswith("/api/") and path != "/api/v1/health":
            header = request.headers.get("Authorization", "")
            given = header[7:] if header.lower().startswith("bearer ") else ""
            cookie = request.cookies.get(_TOKEN_COOKIE, "")
            if given != token and cookie != token:
                return _error(request_id, "unauthorized",
                              "缺少或错误的 Authorization: Bearer <token>", 401)
        started = time.perf_counter()
        response = await call_next(request)
        response.headers["X-Request-Id"] = request_id
        # 管理 API 自己的请求日志（页面「日志」页的 api 来源）。
        # 静态资源不打，避免一行一条把日志刷满。
        if not path.startswith("/assets/") and path != "/favicon.ico":
            elapsed = (time.perf_counter() - started) * 1000
            api_logs.append_api_log(
                f"[api] {request.method} {path} -> {response.status_code} "
                f"{elapsed:.0f}ms req={request_id}"
            )
        # 打开管理台首页时种 cookie：浏览器里就不用再粘贴 token（HttpOnly，JS 读不到）。
        if token and path == "/" and response.status_code == 200:
            response.set_cookie(
                _TOKEN_COOKIE, token, httponly=True, samesite="strict", path="/",
            )
        return response

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):  # noqa: ANN001
        request_id = request.headers.get("X-Request-Id") or uuid.uuid4().hex[:12]
        return _error(request_id, "internal", f"{type(exc).__name__}: {exc}", 500)

    # ---------------------------------------------------- 健康与状态
    @app.get("/api/v1/health", response_model=schemas.Health, tags=["meta"])
    def health() -> schemas.Health:
        from memory.scml_mind import _short_git_version

        return schemas.Health(ok=True, version=_short_git_version() or "", time=_now())

    @app.get("/api/v1/status", response_model=schemas.ServiceStatus, tags=["meta"])
    def status() -> schemas.ServiceStatus:
        """服务活着没。读 `service_ctl` 的 status.json（和命令行同一份事实）。"""
        import sys

        sys.path.insert(0, str(ROOT / "tools"))
        import service_ctl

        directory, status_path = service_ctl._locate()
        data = service_ctl._read_status(status_path)
        alive = bool(data) and (
            service_ctl._alive(data) or service_ctl._pid_alive(data.get("pid"))
        )
        return schemas.ServiceStatus(
            ok=bool(data), alive=alive, directory=str(directory),
            state=data.get("state"), pid=data.get("pid"),
            persona=data.get("persona"), started_at=data.get("started_at"),
            updated_at=data.get("updated_at"), stats=data.get("stats"),
        )

    @app.get("/api/v1/handlers", response_model=list[schemas.HandlerInfo], tags=["ops"])
    def handlers() -> list[schemas.HandlerInfo]:
        """页面允许做的写操作（**不要在前端硬编码**，每次从这读）。"""
        _, runner = _ops()
        return [schemas.HandlerInfo(**item) for item in runner.handlers_view()]

    # ---------------------------------------------------- 读：用户 / 停服 / 规则
    @app.get("/api/v1/users", response_model=schemas.Page[schemas.UserRow], tags=["users"])
    def users(limit: int = Query(50, ge=1, le=200),
              cursor: str | None = None) -> schemas.Page[schemas.UserRow]:
        from store.user_registry import UserRegistry

        registry = UserRegistry()
        rows = registry.list_users()          # 按 user_no 升序
        items, next_cursor = _after_cursor(
            rows, cursor, "chat_id", "user_no", limit, descending=False
        )
        out = [
            schemas.UserRow(
                **{k: row[k] for k in (
                    "user_no", "chat_id", "alias", "persona", "extra_prompt",
                    "note", "created_at", "updated_at")},
                label=registry.label(row["chat_id"]),
            )
            for row in items
        ]
        return schemas.Page[schemas.UserRow](items=out, next_cursor=next_cursor)

    @app.get("/api/v1/muted", response_model=schemas.Page[schemas.MuteEntry], tags=["users"])
    def muted(limit: int = Query(50, ge=1, le=200),
              cursor: str | None = None) -> schemas.Page[schemas.MuteEntry]:
        from service import mute as mute_mod

        rows = [
            {"chat_id": chat, **entry}
            for chat, entry in mute_mod.list_muted().items()
        ]
        rows.sort(key=lambda row: row["chat_id"])
        items, next_cursor = _after_cursor(
            rows, cursor, "chat_id", "chat_id", limit, descending=False
        )
        return schemas.Page[schemas.MuteEntry](
            items=[schemas.MuteEntry(**row) for row in items],
            next_cursor=next_cursor,
        )

    @app.get("/api/v1/rules", response_model=schemas.RulePage, tags=["prompts"])
    def rules(user: str = "", tenant: str = "default", scope: str = "all",
              q: str = "", limit: int = Query(50, ge=1, le=200),
              cursor: str | None = None) -> schemas.RulePage:
        """**这个用户**已生效的常驻规则（合并 global → user → thread）。

        弹层用：`scope=all|global|user` 过滤、`q` 搜 key/value、游标翻页。
        """
        from store.log_store import LogStore
        from store.profile_store import user_owner

        store = LogStore(_tenant_db(tenant))
        rows = store.effective_standing_rules(str(thread_id_hint(q)))
        owner = user_owner(user) if user else ""
        wanted = str(scope or "all")
        items = []
        for row in rows:
            item_scope = str(row.get("scope") or "")
            if wanted != "all" and item_scope != wanted:
                continue
            if q and q not in str(row.get("key") or "") and q not in str(row.get("value") or ""):
                continue
            origin = "base" if str(row.get("key") or "").startswith(("response.", "style.")) else "user"
            items.append(schemas.RuleItem(
                key=str(row.get("key") or ""), value=str(row.get("value") or ""),
                scope=item_scope, owner_id=str(row.get("owner_id") or ""),
                status=str(row.get("status") or "active"),
                priority=int(row.get("priority") or 0), origin=origin,
                updated_at=str(row.get("updated_at") or ""),
            ))
        items.sort(key=lambda item: (item.scope != "user", -item.priority, item.key))
        cut = _decode_cursor(cursor)
        if cut is not None:
            items = [item for item in items
                     if (item.scope, item.key) > (cut[0], cut[1])]
        page = items[:limit]
        next_cursor = (f"{page[-1].scope}|{page[-1].key}"
                       if len(items) > limit and page else None)
        counts = {
            "total": len(items),
            "global": sum(1 for item in items if item.scope == "global"),
            "user": sum(1 for item in items if item.scope == "user"),
        }
        return schemas.RulePage(user=user, owner=owner, items=page,
                                next_cursor=next_cursor, counts=counts)

    @app.get("/api/v1/prompts/overview", response_model=schemas.PromptOverview,
             tags=["prompts"])
    def prompts_overview(tenant: str = "default") -> schemas.PromptOverview:
        """提示词主页：**每个用户一行数字**（规则数、画像数、人格、补充要求）。

        只读汇总，不读规则正文 —— 主页要能"一眼看完有几个人、各多少条"。
        """
        import config as _config
        from service.tenants import tenant_name
        from store.condensed_store import CondensedStore  # noqa: F401（保持依赖显式）
        from store.log_store import LogStore
        from store.profile_store import ProfileStore
        from store.user_registry import UserRegistry

        registry = UserRegistry()
        profiles = ProfileStore()
        cards = []
        total = 0
        for row in registry.list_users():
            chat_id = str(row.get("chat_id") or "")
            name = tenant_name(chat_id)
            try:
                rule_rows = LogStore(_tenant_db(name)).effective_standing_rules()
            except Exception:  # noqa: BLE001
                rule_rows = []
            counts = {"global": 0, "user": 0}
            for rule in rule_rows:
                counts[str(rule.get("scope") or "")] = counts.get(
                    str(rule.get("scope") or ""), 0) + 1
            profile_count = len(profiles.effective(f"U{int(row['user_no']):03d}"))
            total += len(rule_rows)
            cards.append(schemas.PromptUserCard(
                user_no=int(row["user_no"]), owner=f"U{int(row['user_no']):03d}",
                chat_id=chat_id, tenant=name, alias=str(row.get("alias") or ""),
                label=registry.label(chat_id),
                persona=str(row.get("persona") or _config.SCML_PERSONA),
                persona_overridden=bool(str(row.get("persona") or "").strip()),
                rule_total=len(rule_rows),
                rule_default=counts.get("global", 0),
                rule_user=counts.get("user", 0),
                profile_count=profile_count,
                extra_prompt_len=len(str(row.get("extra_prompt") or "")),
                updated_at=str(row.get("updated_at") or ""),
            ))
        return schemas.PromptOverview(
            users=cards, default_persona=str(_config.SCML_PERSONA), total_rules=total,
        )

    @app.get("/api/v1/prompt-presets", response_model=list[schemas.PresetItem],
             tags=["prompts"])
    def prompt_presets() -> list[schemas.PresetItem]:
        """一键添加的建议库（点一下只填文字，不直接写库）。"""
        from memory import prompt_presets as presets

        return [
            schemas.PresetItem(
                id=item["id"], category=item["category"],
                category_label=presets.CATEGORIES.get(item["category"], item["category"]),
                label=item["label"], value=item["value"], note=item.get("note", ""),
            )
            for item in presets.PRESETS
        ]

    @app.get("/api/v1/personas", response_model=list[schemas.PersonaItem], tags=["prompts"])
    def personas() -> list[schemas.PersonaItem]:
        """可用人格（给提示词页的"默认人格"选择用）。"""
        from personas import list_personas, load_persona

        out = []
        for name in list_personas():
            text = load_persona(name)
            first = ""
            for line in text.splitlines():
                if line.strip() and not line.startswith("#"):
                    first = line.strip()[:120]
                    break
            out.append(schemas.PersonaItem(name=name, title=name, summary=first))
        return out

    # ---------------------------------------------------- 读：逐轮追踪
    @app.get("/api/v1/tenants", response_model=list[schemas.TenantInfo], tags=["traces"])
    def tenants() -> list[schemas.TenantInfo]:
        """有哪些会话库（每个 chat 一个库），各自多少条对话/最新时间。

        控制台默认 `tenant=all` 就是这个列表的来源 —— 早先只查 `default`，
        所以朋友那边的对话一条都看不到。
        """
        from store.paths import users_root

        out = []
        root = users_root()
        if root.is_dir():
            for directory in sorted(root.iterdir()):
                db = directory / "store.db"
                if not directory.is_dir() or not db.is_file():
                    continue
                item = schemas.TenantInfo(name=directory.name, db=str(db))
                try:
                    store = TraceStore(db)
                    rows = store.list_traces(limit=1)
                    item.trace_count = int(store.counts().get("traces", 0))
                    item.last_trace_at = rows[0]["started_at"] if rows else ""
                except Exception:  # noqa: BLE001 —— 老库没有 trace 表也照常列出来
                    item.trace_count = 0
                out.append(item)
        out.sort(key=lambda item: (item.last_trace_at or ""), reverse=True)
        return out

    @app.get("/api/v1/traces", response_model=schemas.Page[schemas.TraceSummary], tags=["traces"])
    def traces(tenant: str = "all", chat_id: str | None = None,
               status: str | None = None, limit: int = Query(50, ge=1, le=200),
               cursor: str | None = None) -> schemas.Page[schemas.TraceSummary]:
        """逐轮追踪列表。`tenant=all`（默认）会跨所有会话库合并。

        为什么要 `all`：控制台原来只查 `default`，而每个 chat 是独立库 ——
        别人聊得再多，页面也是空的。
        """
        from store.paths import users_root

        names = [tenant] if tenant and tenant != "all" else [
            item.name for item in tenants()
        ]
        rows: list[dict] = []
        for name in names:
            try:
                store = TraceStore(_tenant_db(name))
                for row in store.list_traces(chat_id=chat_id, status=status,
                                             limit=max(limit * 2, 200)):
                    row["tenant"] = name
                    rows.append(row)
            except Exception:  # noqa: BLE001 —— 单个库坏了不能拖垮整页
                continue
        rows.sort(key=lambda row: (str(row.get("started_at") or ""),
                                   str(row.get("trace_id") or "")), reverse=True)
        items, next_cursor = _after_cursor(rows, cursor, "started_at", "trace_id", limit)
        return schemas.Page[schemas.TraceSummary](
            items=[schemas.TraceSummary(**row) for row in items],
            next_cursor=next_cursor,
        )

    @app.get("/api/v1/traces/{trace_id}", response_model=schemas.TraceDetail, tags=["traces"])
    def trace_detail(trace_id: str, tenant: str = "default",
                     include: str = "", request: Request = None) -> Any:  # type: ignore[assignment]
        """单轮详情。

        `include` 留空 = 只返回汇总 + `blob_meta`（**不返回大块正文**）。
        要正文就 `?include=prompt,retrieval`（或 `all`），或者单独取
        `/traces/{trace_id}/blobs/{name}`。

        为什么要这样：prompt 可能是几 MB，详情页一打开就全拉会卡死；
        而页面 90% 的时间只想看"这轮发生了什么"。
        """
        # `tenant=all`：不知道这条 trace 属于哪个会话库时，挨个找（控制台默认就是 all）
        names = [tenant] if tenant and tenant != "all" else [
            info.name for info in tenants()
        ]
        item = None
        for name in names:
            try:
                item = TraceStore(_tenant_db(name)).get(trace_id)
            except Exception:  # noqa: BLE001
                item = None
            if item:
                break
        if not item:
            request_id = (request.headers.get("X-Request-Id") if request else "") or ""
            return _error(request_id, "not_found", f"没有这条 trace：{trace_id}", 404)
        blobs = item.pop("blobs", {}) or {}
        wanted = [part.strip() for part in str(include or "").split(",") if part.strip()]
        # ⚠️ 默认（include 为空）**一块都不给** —— 反过来写会把几 MB 的 prompt
        #    塞给详情页（踩过：断言"默认不返回大块"当场红）。
        names = list(blobs) if "all" in wanted else [
            name for name in wanted if name in blobs
        ]
        selected = {name: blobs.get(name) for name in names}
        return schemas.TraceDetail(
            **item,
            blobs=schemas.TraceBlobs(**selected) if selected else None,
            blob_meta=_blob_meta(blobs),
            included=sorted(selected),
        )

    @app.get("/api/v1/traces/{trace_id}/blobs/{name}", response_model=schemas.TraceBlob,
             tags=["traces"])
    def trace_blob(trace_id: str, name: str, tenant: str = "default",
                   request: Request = None) -> Any:  # type: ignore[assignment]
        """单独取一个大块（展开时才请求，避免一次拉几 MB）。"""
        store = TraceStore(_tenant_db(tenant))
        item = store.get(trace_id)
        if not item:
            request_id = (request.headers.get("X-Request-Id") if request else "") or ""
            return _error(request_id, "not_found", f"没有这条 trace：{trace_id}", 404)
        blobs = item.get("blobs") or {}
        if name not in blobs:
            request_id = (request.headers.get("X-Request-Id") if request else "") or ""
            return _error(
                request_id, "not_found",
                f"没有这个块：{name}（可选：{', '.join(sorted(blobs))}）", 404,
            )
        return schemas.TraceBlob(name=name, value=blobs.get(name))

    # ---------------------------------------------------- 读：用户画像
    @app.get("/api/v1/profiles/{user}", response_model=schemas.ProfileView, tags=["profiles"])
    def profile(user: str, thread_id: str = "") -> schemas.ProfileView:
        """这个人的画像（**合并后的有效值**）+ 下一轮真正会被注入的那段文本。

        `items` 里每条都带 `scope`：看到 `scope=global` 就知道它是继承来的。
        页面要显示"这句话从哪继承的"，靠的就是这个字段。
        """
        from store.profile_store import DEFAULT_MAX_CHARS, ProfileStore, user_owner

        store = ProfileStore()
        merged = store.effective(user, thread_id)
        order = {name: index for index, name in enumerate(("identity", "preference", "context"))}
        items = sorted(
            (
                schemas.ProfileRow(
                    scope=str(row["scope"]), owner=str(row["owner"]),
                    section=str(row["section"]), key=str(row["key"]),
                    value=str(row["value"]), source=str(row["source"]),
                    locked=bool(row["locked"]), confidence=float(row["confidence"]),
                    source_refs=str(row.get("source_refs") or ""),
                    updated_at=str(row.get("updated_at") or ""),
                )
                for row in merged.values()
            ),
            key=lambda item: (order.get(item.section, 9), item.key),
        )
        rendered = store.render(user, thread_id)
        return schemas.ProfileView(
            user=user, owner=user_owner(user), thread_id=thread_id,
            items=items, rendered=rendered, rendered_chars=len(rendered),
            max_chars=DEFAULT_MAX_CHARS,
        )

    # ---------------------------------------------------- 写：只能走执行器
    @app.post("/api/v1/ops", response_model=schemas.Operation, tags=["ops"],
              status_code=201)
    def submit_op(body: schemas.OpSubmit, request: Request):
        """提交写操作。

        - `dry_run=true` → 返回 `waiting_confirmation`（**没有副作用**）；
        - 带 `idempotency_key` 时重复提交返回同一条记录；
        - 危险/长任务/写锁范围见 `GET /api/v1/handlers`。
        """
        request_id = request.headers.get("X-Request-Id") or ""
        key = body.idempotency_key or request.headers.get("Idempotency-Key")
        try:
            _, runner = _ops()
            op = runner.submit(
                body.type, body.payload, target=body.target, reason=body.reason,
                idempotency_key=key, dry_run=body.dry_run,
                confirm_of=body.confirm_of, preview_hash=body.preview_hash,
            )
        except ValueError as exc:
            message = str(exc)
            code = "conflict" if "幂等键" in message else (
                "unknown_type" if "没有这个操作" in message else "invalid"
            )
            status = 409 if code == "conflict" else (404 if code == "unknown_type" else 400)
            return _error(request_id, code, message, status)
        return _op_view(op)

    @app.post("/api/v1/ops/{operation_id}/confirm", response_model=schemas.Operation,
              tags=["ops"])
    def confirm_op(operation_id: str, body: schemas.OpConfirm, request: Request):
        """确认一次 dry-run 的结果，执行**同一条**操作。

        必须带 dry-run 返回的 `preview_hash`：
        参数或目标状态在预检之后变了，会被拒绝（409），需要重新 dry-run。
        """
        request_id = request.headers.get("X-Request-Id") or ""
        try:
            _, runner = _ops()
            op = runner.confirm(operation_id, preview_hash=body.preview_hash)
        except ValueError as exc:
            message = str(exc)
            code = "not_found" if "没有这条预检" in message else (
                "stale_preview" if ("过期" in message or "变了" in message) else "invalid"
            )
            status = 404 if code == "not_found" else (409 if code == "stale_preview" else 400)
            return _error(request_id, code, message, status)
        return _op_view(op)

    @app.get("/api/v1/ops", response_model=schemas.Page[schemas.Operation], tags=["ops"])
    def list_ops(status: str | None = None, type: str | None = None,
                 limit: int = Query(50, ge=1, le=200),
                 cursor: str | None = None) -> schemas.Page[schemas.Operation]:
        store, _ = _ops()
        rows = store.list_ops(status=status, op_type=type, limit=max(limit * 2, 200))
        items, next_cursor = _after_cursor(rows, cursor, "created_at", "operation_id", limit)
        return schemas.Page[schemas.Operation](
            items=[_op_view(row) for row in items], next_cursor=next_cursor,
        )

    @app.get("/api/v1/ops/{operation_id}", response_model=schemas.Operation, tags=["ops"])
    def show_op(operation_id: str, request: Request):
        store, _ = _ops()
        row = store.get(operation_id)
        if not row:
            request_id = request.headers.get("X-Request-Id") or ""
            return _error(request_id, "not_found", f"没有这个操作：{operation_id}", 404)
        return _op_view(row)

    # ---------------------------------------------------- 子智能体
    @app.get("/api/v1/agents", response_model=list[schemas.AgentRow], tags=["agents"])
    def agents() -> list[schemas.AgentRow]:
        """子智能体列表（含每个的最近一次运行）。默认全部停用。"""
        from agent.subagents import ensure_seeded
        from store.agent_store import AgentStore

        store = AgentStore()
        ensure_seeded(store)
        rows = []
        for item in store.list_agents():
            runs = store.list_runs(agent=item["name"], limit=1)
            rows.append(schemas.AgentRow(
                **{key: item[key] for key in (
                    "name", "label", "kind", "enabled", "trigger", "max_rounds",
                    "max_calls", "timeout_s", "tools", "updated_at")},
                last_run=schemas.AgentRun(**runs[0]) if runs else None,
            ))
        return rows

    @app.get("/api/v1/proactive", response_model=schemas.ProactiveView, tags=["agents"])
    def proactive(owner: str = "", limit: int = Query(20, ge=1, le=100)) -> schemas.ProactiveView:
        """主动消息：配置（带继承来源）+ 各会话状态 + 最近事件。

        **默认关闭**：`enabled=false` 时不会排期、也不会发送。
        """
        from store.proactive_store import ProactiveStore

        store = ProactiveStore()
        raw = store.raw_config(owner_id=owner)
        cfg = store.typed_config(owner_id=owner)
        return schemas.ProactiveView(
            enabled=bool(cfg.get("enabled")),
            config=[schemas.ProactiveConfigItem(key=key, value=item["value"],
                                                source=item["source"],
                                                scope=item["scope"])
                    for key, item in raw.items()],
            states=[schemas.ProactiveState(**row) for row in store.list_states(limit=50)],
            events=[schemas.ProactiveEvent(**row) for row in store.list_events(limit=limit)],
        )

    @app.get("/api/v1/prompt-candidates", response_model=list[schemas.PromptCandidate],
             tags=["agents"])
    def prompt_candidates(status: str = "pending",
                          limit: int = Query(50, ge=1, le=200)) -> list[schemas.PromptCandidate]:
        """提示词候选（默认只看待审）。**候选本身不改任何东西。**"""
        from store.candidate_store import CandidateStore

        rows = CandidateStore().list(status=status, limit=limit)
        return [schemas.PromptCandidate(**row) for row in rows]

    @app.get("/api/v1/agents/{name}/runs", response_model=list[schemas.AgentRun],
             tags=["agents"])
    def agent_runs(name: str, limit: int = Query(20, ge=1, le=100)) -> list[schemas.AgentRun]:
        """某个子智能体的运行记录（最新的在前）。"""
        from store.agent_store import AgentStore

        return [schemas.AgentRun(**row) for row in
                AgentStore().list_runs(agent=name, limit=limit)]

    @app.get("/api/v1/agents/runs/{run_id}", response_model=schemas.AgentRun, tags=["agents"])
    def agent_run_detail(run_id: str, request: Request):
        """一次运行的完整输出（报告/候选）。"""
        from store.agent_store import AgentStore

        row = AgentStore().get_run(run_id)
        if not row:
            request_id = request.headers.get("X-Request-Id") or ""
            return _error(request_id, "not_found", f"没有这次运行：{run_id}", 404)
        return schemas.AgentRun(**row)

    # ---------------------------------------------------- 读：工具与 MCP
    @app.get("/api/v1/tools", response_model=schemas.ToolsView, tags=["tools"])
    def tools(user: str = "", thread_id: str = "") -> schemas.ToolsView:
        """内置工具的**默认列表** + 这个用户当前生效状态 + 覆盖记录 + MCP 登记。

        `scope` 告诉你这条是被哪一层决定的：空 = 内置默认，`user`/`thread` = 被覆盖。
        """
        from agent.tools import BUILTIN_TOOLS, effective_tools
        from store.profile_store import user_owner
        from store.tool_store import ToolStore

        state = effective_tools(user, thread_id)
        store = ToolStore()
        owner = user_owner(user) if user else ""
        overrides = store.list_rows()
        items = [
            schemas.ToolRow(
                name=name,
                label=str(item.get("label") or name),
                description=str(item.get("description") or ""),
                default_enabled=bool(BUILTIN_TOOLS[name].default_enabled)
                if name in BUILTIN_TOOLS else False,
                enabled=bool(item.get("enabled")),
                scope=str(item.get("scope") or ""),
                owner=str(item.get("owner") or ""),
                config=dict(item.get("config") or {}),
                cost_note=str(BUILTIN_TOOLS[name].cost_note)
                if name in BUILTIN_TOOLS else "",
            )
            for name, item in state.items()
        ]
        return schemas.ToolsView(
            user=user, owner=owner, thread_id=thread_id, items=items,
            overrides=[schemas.ToolOverride(**row) for row in overrides],
            mcp=[schemas.McpServer(**row) for row in store.list_mcp()],
        )

    # ---------------------------------------------------- 读：日志
    @app.get("/api/v1/logs", response_model=schemas.LogView, tags=["logs"])
    def logs(source: str = "service", tenant: str = "default",
             tail: int = Query(200, ge=1, le=2000), q: str = "") -> schemas.LogView:
        """某个来源的最后 N 行日志（`service` / `console` / `api`）。

        `q` 做关键词过滤；返回的每行带 `line_no`，点开详情时用它取上下文。
        """
        try:
            data = api_logs.tail(source, tenant=tenant, limit=tail, q=q)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return schemas.LogView(
            **data,
            sources=[schemas.LogSource(**item) for item in api_logs.sources_view(tenant)],
        )

    @app.get("/api/v1/logs/context", response_model=schemas.LogView, tags=["logs"])
    def logs_context(source: str = "service", line_no: int = 1,
                     tenant: str = "default", radius: int = Query(20, ge=1, le=200),
                     ) -> schemas.LogView:
        """取某一行前后 N 行（页面点一行看"具体状况"）。"""
        try:
            data = api_logs.context(source, line_no=line_no, tenant=tenant,
                                    radius=radius)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return schemas.LogView(
            **data,
            sources=[schemas.LogSource(**item) for item in api_logs.sources_view(tenant)],
        )

    # ---------------------------------------------------- 读：LLM Key
    @app.get("/api/v1/keys", response_model=list[schemas.KeyRow], tags=["keys"])
    def list_keys():
        """已登记的 LLM Key（只返回掩码）。切换/删除走 `/ops`。"""
        from store.key_store import KeyStore

        return [schemas.KeyRow(**item) for item in KeyStore().list()]

    @app.get("/api/v1/keys/current", response_model=schemas.KeyCurrent, tags=["keys"])
    def current_key_view():
        """当前实际生效的 Key（掩码 + 来源）。"""
        from store.key_store import current_view

        return schemas.KeyCurrent(**current_view())

    # ---------------------------------------------------- 静态前端
    web_dist = ROOT / "web" / "dist"
    if web_dist.is_dir():
        from fastapi.responses import FileResponse
        from fastapi.staticfiles import StaticFiles

        assets_dir = web_dist / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="web-assets")

        @app.get("/", include_in_schema=False)
        def _spa_root():
            return FileResponse(str(web_dist / "index.html"))

        @app.get("/{path:path}", include_in_schema=False)
        def _spa(path: str, request: Request):
            """SPA 兜底：非 API/文档路径回 index.html，让前端路由接管。"""
            request_id = request.headers.get("X-Request-Id") or ""
            if path.startswith(("api/", "docs", "openapi")):
                return _error(request_id, "not_found", f"没有这个路径：{path}", 404)
            candidate = web_dist / path
            if candidate.is_file():
                return FileResponse(str(candidate))
            return FileResponse(str(web_dist / "index.html"))

    return app



def thread_id_hint(q: str) -> str:
    """弹层按话题线看规则时，前端可以传 `q=thread:<id>`（简化的口子）。"""
    text = str(q or "")
    if text.startswith("thread:"):
        return text[len("thread:"):]
    return ""


def _blob_meta(blobs: dict[str, Any]) -> dict[str, int]:
    """各块的"有多大"元信息（页面用来显示"prompt 2.1MB，点击展开"）。"""
    prompt = blobs.get("prompt") or []
    retrieval = blobs.get("retrieval") or []
    return {
        "prompt_messages": len(prompt),
        "prompt_chars": sum(len(str(item.get("content") or "")) for item in prompt
                            if isinstance(item, dict)),
        "retrieval_hits": len(retrieval),
        "bubbles": len(blobs.get("bubbles") or []),
        "config_keys": len(blobs.get("config") or {}),
        "working_set_chars": len(str(blobs.get("working_set") or "")),
    }


def _op_view(row: dict[str, Any]) -> schemas.Operation:
    """把台账行转成 API 视图（JSON 列解开，页面不用二次 parse）。"""
    import json

    def _parse(text: Any) -> Any:
        if not text:
            return None
        try:
            return json.loads(str(text))
        except json.JSONDecodeError:
            return str(text)

    return schemas.Operation(
        operation_id=str(row.get("operation_id") or ""),
        op_type=str(row.get("op_type") or ""),
        target=str(row.get("target") or ""),
        requested_by=str(row.get("requested_by") or ""),
        reason=str(row.get("reason") or ""),
        status=str(row.get("status") or ""),
        stage=str(row.get("stage") or ""),
        error=str(row.get("error") or ""),
        dry_run=bool(row.get("dry_run")),
        preview_hash=str(row.get("preview_hash") or ""),
        expires_at=row.get("expires_at"),
        confirmed_at=row.get("confirmed_at"),
        created_at=str(row.get("created_at") or ""),
        started_at=row.get("started_at"),
        finished_at=row.get("finished_at"),
        payload=_parse(row.get("payload_json")),
        before=_parse(row.get("before_json")),
        after=_parse(row.get("after_json")),
        result=_parse(row.get("result_json")),
    )


app = create_app()
