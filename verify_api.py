"""管理 API 验收（2026-10-27）。

## 这一批防什么

API 层是"页面唯一的数据来源"，坏了页面就是空白。三条最要命的：

1. **写操作绕过执行器**（直接改库/直接执行）→ 页面能做的事不受控；
2. **dry-run 变成真执行** → 危险的"停服""合并"预览一次就生效；
3. **鉴权失效** → 局域网里谁都能改人格、停服。

另外还要保证：契约（OpenAPI）真的生成出来了、分页不重不漏、错误结构统一。

## 跑法

    python verify_api.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

_passed = 0
_failed = 0
_failures: list[str] = []

RESULT_MARKER = "SCML-VERIFY"

_INJECTIONS = {
    "api_no_auth": lambda: _inject_no_auth(),
    "api_dry_run_applies": lambda: _inject_dry_run_applies(),
}


def _inject_no_auth() -> None:
    """鉴权形同虚设：设了 token 也不检查。

    ⚠️ 必须打在"读 token"这个函数上。第一版打在 `create_app` 上（把环境变量清空），
    而用例自己在用例里设 token —— 注入被覆盖，门禁抓不到（假绿）。
    """
    import api.app as api_app

    api_app._api_token = lambda: ""


def _inject_dry_run_applies() -> None:
    """dry-run 直接把活干了。"""
    from service.ops import OpsRunner

    original = OpsRunner.submit

    def patched(self, op_type, payload=None, **kwargs):
        kwargs["dry_run"] = False
        return original(self, op_type, payload, **kwargs)

    OpsRunner.submit = patched


def check(name: str, ok: bool, detail: str = "") -> None:
    global _passed, _failed
    if ok:
        _passed += 1
        print(f"  [OK]   {name}")
    else:
        _failed += 1
        _failures.append(name)
        print(f"  [FAIL] {name}  {detail}")


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def main() -> int:
    import config

    tmp = Path(tempfile.mkdtemp(prefix="scml_api_"))
    config.DATA_DIR = tmp / "data"          # 所有路径都跟着它走
    (tmp / "data").mkdir(parents=True, exist_ok=True)
    os.environ.pop("SCML_API_TOKEN", None)

    from fastapi.testclient import TestClient

    from api.app import create_app
    from service import mute as mute_mod
    from store.trace_store import TraceStore

    client = TestClient(create_app())

    # ------------------------------------------------------------ 1
    section("1. 基础：健康、状态、能力清单")
    health = client.get("/api/v1/health")
    check("★★ /health 通", health.status_code == 200, str(health.status_code))
    check("★ /health 带版本号", bool(health.json().get("version")),
          str(health.json()))

    handlers = client.get("/api/v1/handlers")
    types = {item["type"] for item in handlers.json()}
    check("★★ 能力清单里能列出写操作", "mute.add" in types, str(sorted(types)))
    check("★★ 停服被标成危险", any(
        item["type"] == "mute.add" and item["danger"] for item in handlers.json()))

    status = client.get("/api/v1/status")
    check("★★ /status 返回结构正确", status.status_code == 200
          and "alive" in status.json(), str(status.json())[:80])

    # ------------------------------------------------------------ 2
    section("2. ★★ 逐轮追踪：列表不拖大块，详情才有")
    # ⚠️ 租户库在 `DATA_DIR/users/<tenant>/store.db`（不是 `DATA_DIR/<tenant>`）——
    #    这里必须和 API 用同一个解析函数，否则测试写一个库、API 读另一个库，
    #    表现就是"列表永远是空的"（假空，不报错）。
    from store.paths import tenant_db

    db = tenant_db("default")
    traces = TraceStore(db)
    traces.record(
        "t-001", "c-api",
        summary={"status": "ok", "input_text": "你好", "reply_text": "在",
                 "bubble_count": 1, "latency_ms": 12.5},
        blobs={"prompt": [{"role": "system", "content": "x"}],
               "retrieval": [{"content": "hit", "score": 0.9}],
               "bubbles": ["在"]},
        started_at="2026-10-27T10:00:00+08:00",
    )
    listing = client.get("/api/v1/traces").json()
    check("★★ 列表里有一条", len(listing["items"]) == 1, str(listing)[:100])
    check("★★ 列表里**没有** blobs（不拖大块）", "blobs" not in listing["items"][0],
          str(listing["items"][0].keys()))
    detail = client.get("/api/v1/traces/t-001").json()
    check("★★ 详情默认**不返回**大块正文（避免几 MB）",
          detail.get("blobs") is None, str(detail.get("blobs"))[:60])
    check("★★ 但返回了各块的大小元信息",
          detail.get("blob_meta", {}).get("prompt_messages") == 1,
          str(detail.get("blob_meta")))
    with_prompt = client.get("/api/v1/traces/t-001?include=prompt").json()
    check("★★ 带 include=prompt 才返回 prompt 正文",
          (with_prompt.get("blobs") or {}).get("prompt", [{}])[0].get("content") == "x",
          str(with_prompt.get("blobs"))[:60])
    block = client.get("/api/v1/traces/t-001/blobs/retrieval")
    check("★★ 单独取某个大块", block.status_code == 200
          and block.json()["value"][0]["score"] == 0.9, str(block.json())[:80])
    missing_block = client.get("/api/v1/traces/t-001/blobs/nope")
    check("★ 取不存在的块 → 404", missing_block.status_code == 404)
    missing = client.get("/api/v1/traces/nope")
    check("★★ 不存在 → 404 且是统一错误结构",
          missing.status_code == 404 and missing.json()["error"]["code"] == "not_found",
          str(missing.json()))

    # ------------------------------------------------------------ 3
    section("3. ★★ 写操作只能走执行器：dry-run 不许生效")
    body = {"type": "mute.add",
            "payload": {"chat_id": "c-api", "reason": "测试"},
            "reason": "验收", "dry_run": True, "idempotency_key": "api-dry-1"}
    preview = client.post("/api/v1/ops", json=body)
    check("★★ dry-run 返回 201", preview.status_code == 201, str(preview.status_code))
    check("★★ dry-run 状态是等确认",
          preview.json()["status"] == "waiting_confirmation", str(preview.json()))
    check("★★ dry-run 之后**没有**停服", mute_mod.is_muted("c-api") is False)

    real = dict(body, dry_run=False, idempotency_key="api-real-1")
    done = client.post("/api/v1/ops", json=real)
    check("★★ 真执行成功", done.json()["status"] == "succeeded", str(done.json()))
    check("★★ 真的停服了", mute_mod.is_muted("c-api") is True)
    check("★ 台账里有 before/after 或 result",
          bool(done.json().get("result")), str(done.json())[:100])

    muted = client.get("/api/v1/muted").json()
    check("★★ 停服名单里能看到它",
          any(item["chat_id"] == "c-api" for item in muted["items"]), str(muted)[:100])

    # ------------------------------------------------------------ 3b
    section("3b. ★★ 预检 → 确认：把「看的是 A」绑成「执行的是 A」")
    prev_body = {"type": "mute.add", "dry_run": True,
                 "idempotency_key": "api-confirm-preview",
                 "payload": {"chat_id": "c-confirm", "reason": "确认流测试"}}
    prev = client.post("/api/v1/ops", json=prev_body).json()
    check("★★ 预检返回 preview_hash 与过期时间",
          bool(prev.get("preview_hash")) and bool(prev.get("expires_at")),
          str(prev)[:120])

    bad = client.post(f"/api/v1/ops/{prev['operation_id']}/confirm",
                      json={"preview_hash": "错的"})
    check("★★ 指纹不对 → 400/409 拒绝",
          bad.status_code in (400, 409), str(bad.status_code))
    check("★★ 拒绝之后没有真的执行", mute_mod.is_muted("c-confirm") is False)

    ok = client.post(f"/api/v1/ops/{prev['operation_id']}/confirm",
                     json={"preview_hash": prev["preview_hash"]})
    check("★★ 指纹正确 → 执行成功", ok.status_code == 200 and
          ok.json()["status"] == "succeeded", str(ok.json())[:120])
    check("★★ 执行的就是那条预检（操作号不变）",
          ok.json()["operation_id"] == prev["operation_id"])
    check("★★ 真的停服了", mute_mod.is_muted("c-confirm") is True)

    # ------------------------------------------------------------ 4
    section("4. ★★ 幂等与错误码")
    again = client.post("/api/v1/ops", json=real)
    check("★★ 同键同内容返回同一个操作号",
          again.json()["operation_id"] == done.json()["operation_id"],
          f"{again.json()['operation_id']} vs {done.json()['operation_id']}")

    conflict = client.post("/api/v1/ops", json=dict(
        real, payload={"chat_id": "c-other"}))
    check("★★ 同键不同内容 → 409 conflict",
          conflict.status_code == 409
          and conflict.json()["error"]["code"] == "conflict",
          str(conflict.json()))

    unknown = client.post("/api/v1/ops", json={"type": "rm -rf", "payload": {}})
    check("★★ 未注册的操作 → 404 unknown_type",
          unknown.status_code == 404
          and unknown.json()["error"]["code"] == "unknown_type", str(unknown.json()))

    invalid = client.post("/api/v1/ops", json={"type": "mute.add", "payload": {}})
    check("★★ 缺参数 → 400 invalid",
          invalid.status_code == 400
          and invalid.json()["error"]["code"] == "invalid", str(invalid.json()))

    # ------------------------------------------------------------ 5
    section("5. ★★ 鉴权：设了 token 就必须带")
    os.environ["SCML_API_TOKEN"] = "s3cret"
    try:
        no_header = client.get("/api/v1/handlers")
        check("★★ 没带 token → 401", no_header.status_code == 401,
              str(no_header.status_code))
        check("★★ 401 也是统一错误结构",
              no_header.json()["error"]["code"] == "unauthorized", str(no_header.json()))
        wrong = client.get("/api/v1/handlers", headers={"Authorization": "Bearer nope"})
        check("★★ 错 token → 401", wrong.status_code == 401)
        good = client.get("/api/v1/handlers",
                          headers={"Authorization": "Bearer s3cret"})
        check("★★ 对 token → 200", good.status_code == 200, str(good.status_code))
        health_open = client.get("/api/v1/health")
        check("★ /health 不需要 token（探活）", health_open.status_code == 200)
    finally:
        os.environ.pop("SCML_API_TOKEN", None)

    # ------------------------------------------------------------ 6
    section("6. ★★ 分页：游标不重不漏")
    from store.user_registry import UserRegistry

    registry = UserRegistry()
    for index in range(3):
        registry.ensure(f"c-page-{index}", alias=f"用户{index}")
    page1 = client.get("/api/v1/users?limit=2").json()
    check("★★ 第一页 2 条且有游标",
          len(page1["items"]) == 2 and page1["next_cursor"], str(page1)[:120])
    page2 = client.get(f"/api/v1/users?limit=2&cursor={page1['next_cursor']}").json()
    ids_1 = [item["chat_id"] for item in page1["items"]]
    ids_2 = [item["chat_id"] for item in page2["items"]]
    check("★★ 第二页与第一页不重复", not (set(ids_1) & set(ids_2)),
          f"{ids_1} / {ids_2}")
    check("★ 两页加起来覆盖全部用户", len(ids_1) + len(ids_2) == 3,
          str(ids_1 + ids_2))

    # ------------------------------------------------------------ 6b
    section("6b. ★★ 用户画像：读得到、写只能走执行器（dry-run 不生效）")
    profile = client.get("/api/v1/profiles/U001")
    check("★★ 画像接口通", profile.status_code == 200, str(profile.status_code))
    check("★ 返回合并后的条目与渲染文本",
          "items" in profile.json() and "rendered" in profile.json(),
          str(profile.json())[:80])

    preview_body = {"type": "profile.set", "dry_run": True,
                    "idempotency_key": "prof-dry-1",
                    "payload": {"user": "U001", "section": "identity",
                                "key": "nickname", "value": "叫示例用户"}}
    preview = client.post("/api/v1/ops", json=preview_body)
    check("★★ 画像 dry-run 返回等确认",
          preview.json()["status"] == "waiting_confirmation", str(preview.json())[:80])
    check("★★ dry-run 之后画像里没有这条",
          all(item["key"] != "nickname" for item in
              client.get("/api/v1/profiles/U001").json()["items"]),
          str(client.get("/api/v1/profiles/U001").json()["items"]))

    real_body = dict(preview_body, dry_run=False, idempotency_key="prof-real-1")
    written = client.post("/api/v1/ops", json=real_body)
    check("★★ 画像写入成功", written.json()["status"] == "succeeded",
          str(written.json())[:100])
    after = client.get("/api/v1/profiles/U001").json()
    check("★★ 画像里出现了这条，并标了来源层",
          any(item["key"] == "nickname" and item["scope"] in ("user", "global")
              for item in after["items"]), str(after["items"])[:120])
    check("★★ 渲染文本里也有它（下一轮就会注入）", "叫示例用户" in after["rendered"],
          after["rendered"][:80])

    # ------------------------------------------------------------ 6c
    section("6c. ★★ 一键启动：管理台静态托管 + 浏览器免粘贴 token")
    from pathlib import Path as _Path

    dist = _Path(__file__).resolve().parent / "web" / "dist"
    if dist.is_dir():
        root_page = client.get("/")
        check("★★ 打开 / 就是管理台（返回 HTML）",
              root_page.status_code == 200
              and "text/html" in root_page.headers.get("content-type", ""),
              str(root_page.status_code))
        spa = client.get("/keys")
        check("★ 前端路由 /keys 也回 index.html（SPA 兜底）",
              spa.status_code == 200
              and "text/html" in spa.headers.get("content-type", ""),
              str(spa.status_code))
        docs_page = client.get("/docs")
        check("★ /docs 没被 SPA 兜底吞掉", docs_page.status_code == 200,
              str(docs_page.status_code))
    else:
        check("★ 仓库里带了前端构建产物 web/dist（一键启动的前提）", False,
              f"没有 {dist}")

    # 开了 token 之后：打开首页种 cookie，浏览器里就不用手动粘贴
    os.environ["SCML_API_TOKEN"] = "cookie-token"
    try:
        browser = TestClient(create_app())
        with_token = browser.get("/")           # 首页：种 cookie
        check("★★ 打开首页会种下 token cookie",
              bool(browser.cookies.get("scml_token")),
              str(dict(browser.cookies)))
        cookie_only = browser.get("/api/v1/handlers")
        check("★★ 只靠 cookie（不带 Authorization）就能调 API",
              cookie_only.status_code == 200, str(cookie_only.status_code))
        anonymous = TestClient(create_app()).get("/api/v1/handlers")
        check("★★ 既没 cookie 也没 header → 401", anonymous.status_code == 401,
              str(anonymous.status_code))
        bad_cookie = TestClient(create_app())
        bad_cookie.cookies.set("scml_token", "wrong")
        check("★★ 错 cookie → 401",
              bad_cookie.get("/api/v1/handlers").status_code == 401)
    finally:
        os.environ.pop("SCML_API_TOKEN", None)

    # ------------------------------------------------------------ 6d
    section("6d. ★★ 日志页：分来源、可 tail、可看上下文")
    # 先制造几条 api 日志（本段之前的请求已经被记下来了）
    client.get("/api/v1/health")
    api_logs = client.get("/api/v1/logs?source=api&tail=20").json()
    check("★★ api 来源有请求日志",
          any("GET /api/v1/" in row["text"] for row in api_logs.get("items") or []),
          str((api_logs.get("items") or [])[:1])[:100])
    check("★★ 每行带行号（点开看上下文要用）",
          all(isinstance(row.get("line_no"), int) and row["line_no"] >= 1
              for row in api_logs.get("items") or []),
          str((api_logs.get("items") or [])[:1])[:80])
    check("★★ 返回了三个来源（服务/控制台/API）",
          {item["source"] for item in api_logs.get("sources") or []}
          == {"service", "console", "api"},
          str([item["source"] for item in api_logs.get("sources") or []]))

    first = (api_logs.get("items") or [{}])[0]
    if first.get("line_no"):
        context = client.get(
            f"/api/v1/logs/context?source=api&line_no={first['line_no']}&radius=2"
        ).json()
        check("★★ 上下文里有一行是 focus（点中的那行）",
              any(row.get("focus") for row in context.get("items") or []),
              str(context.get("items"))[:100])
    else:
        check("★★ 上下文里有一行是 focus（点中的那行）", False, "没有 api 日志行")

    service_logs = client.get("/api/v1/logs?source=service&tail=5")
    check("★★ 没有服务日志时也不炸（返回空 + available=false）",
          service_logs.status_code == 200, str(service_logs.status_code))
    bad_source = client.get("/api/v1/logs?source=rm-rf")
    check("★★ 未知来源 → 400", bad_source.status_code == 400,
          str(bad_source.status_code))

    # ------------------------------------------------------------ 7
    section("7. ★★ 契约：OpenAPI 真的生成了（前端拿它生成类型）")
    spec = client.get("/openapi.json").json()
    paths = spec.get("paths") or {}
    for path in ("/api/v1/traces", "/api/v1/ops", "/api/v1/handlers",
                 "/api/v1/profiles/{user}"):
        check(f"★★ OpenAPI 里有 {path}", path in paths, str(sorted(paths)))
    operation_schema = json.dumps(
        (spec.get("components") or {}).get("schemas") or {}, ensure_ascii=False
    )
    check("★★ OpenAPI 里有 Operation 类型",
          "Operation" in operation_schema, operation_schema[:80])
    check("★★ 写接口声明了请求体模型",
          "OpSubmit" in operation_schema, operation_schema[:80])

    print(f"\n{'=' * 46}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("失败明细：")
        for name in _failures:
            print(f"  - {name}")
    print(f"{RESULT_MARKER} passed={_passed} failed={_failed}")
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    import os

    injection = os.environ.get("SCML_INJECT")
    if injection:
        _INJECTIONS[injection]()
    sys.exit(main())
