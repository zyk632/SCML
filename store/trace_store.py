"""逐轮追踪（turn trace）：每一轮处理落一条"当时到底发生了什么"。

## 为什么要有它

管理页面所有诊断功能的**前置条件**：没有运行时记录，页面只能显示"现在重算一遍"，
而重算出来的东西**不是当时那一轮**（配置可能变了、记忆可能被巩固了）。
用户的原话是"页面里要能看见它为什么这么答"，所以必须**在发生的当刻**落盘。

## 两张表（Kimi 的 14.3：汇总与大型 JSON 分开）

| 表 | 放什么 | 谁读 |
|---|---|---|
| `turn_trace` | 一行一轮的**小字段**：时间、状态、耗时、token、路由/归线结论、人格 | 列表页（一屏几十行，不许拖大字段） |
| `turn_trace_blob` | **大块 JSON**：完整 prompt、检索分解、工作集、配置快照、气泡、trim 信息 | 详情/诊断包（按 trace_id 单条取） |

拆开的原因很实在：列表页要读 50 行，如果把 50 份完整 prompt 一起读出来，
一屏就是几 MB。

## 保留期

默认保留 7 天（`TURN_TRACE_KEEP_DAYS`）。清理时**先删 blob、保留汇总** ——
这样"那几天有没有异常"还查得到，只是看不回原文了（Kimi 的 14.3 也是这个要求）。
L0 原话不受影响：trace 里只存引用与当时的快照，删 trace 不动 `memories`。

## 脱敏

配置快照走**白名单 + 关键词屏蔽**：`*_KEY`、`*_SECRET`、`*_TOKEN`、`AUTH*` 一律写 `***`。
不能"导出诊断包时再过滤"——那之前它已经落盘了。
"""

from __future__ import annotations

import contextlib
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS turn_trace (
    trace_id        TEXT PRIMARY KEY,
    chat_id         TEXT NOT NULL,
    session_id      TEXT NOT NULL DEFAULT '',
    thread_id       TEXT NOT NULL DEFAULT '',
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    status          TEXT NOT NULL DEFAULT 'running',
    stage           TEXT NOT NULL DEFAULT '',
    error           TEXT NOT NULL DEFAULT '',
    input_text      TEXT NOT NULL DEFAULT '',
    reply_text      TEXT NOT NULL DEFAULT '',
    bubble_count    INTEGER NOT NULL DEFAULT 0,
    latency_ms      REAL,
    llm_calls       INTEGER NOT NULL DEFAULT 0,
    prompt_tokens   INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cache_hit_tokens INTEGER NOT NULL DEFAULT 0,
    cache_miss_tokens INTEGER NOT NULL DEFAULT 0,
    confidence      TEXT NOT NULL DEFAULT '',
    source_layer    TEXT NOT NULL DEFAULT '',
    memory_route    TEXT NOT NULL DEFAULT '',
    memory_route_reason TEXT NOT NULL DEFAULT '',
    route_signal    TEXT NOT NULL DEFAULT '',
    route_why       TEXT NOT NULL DEFAULT '',
    persona         TEXT NOT NULL DEFAULT '',
    extra_prompt    TEXT NOT NULL DEFAULT '',
    git_version     TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_trace_chat_time ON turn_trace(chat_id, started_at);
CREATE INDEX IF NOT EXISTS idx_trace_status ON turn_trace(status, started_at);

CREATE TABLE IF NOT EXISTS turn_trace_blob (
    trace_id      TEXT PRIMARY KEY,
    prompt_json   TEXT NOT NULL DEFAULT '',
    retrieval_json TEXT NOT NULL DEFAULT '',
    working_set   TEXT NOT NULL DEFAULT '',
    config_json   TEXT NOT NULL DEFAULT '',
    trim_json     TEXT NOT NULL DEFAULT '',
    bubbles_json  TEXT NOT NULL DEFAULT '',
    tools_json    TEXT NOT NULL DEFAULT '[]'
);
"""

# 汇总里允许写进 `turn_trace` 的字段（其余字段只进 blob）
_SUMMARY_FIELDS = (
    "session_id", "thread_id", "status", "stage", "error", "input_text",
    "reply_text", "bubble_count", "latency_ms", "llm_calls", "prompt_tokens",
    "completion_tokens", "cache_hit_tokens", "cache_miss_tokens", "confidence",
    "source_layer", "memory_route", "memory_route_reason", "route_signal",
    "route_why", "persona", "extra_prompt", "git_version",
)

# 整数列（写库时必须转成 int，不能塞空串）
_INT_FIELDS = (
    "bubble_count", "llm_calls", "prompt_tokens", "completion_tokens",
    "cache_hit_tokens", "cache_miss_tokens",
)

_SECRET_KEY_RE = re.compile(r"(KEY|SECRET|TOKEN|PASSWORD|AUTH)", re.IGNORECASE)


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def redact(value: Any) -> Any:
    """把配置/字典里的秘密换成 `***`（递归）。"""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if _SECRET_KEY_RE.search(str(key)):
                out[key] = "***" if item not in (None, "") else item
            else:
                out[key] = redact(item)
        return out
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    return value


def safe_config(config_module: Any) -> dict[str, Any]:
    """配置快照：**白名单**（`snapshot()`）+ 脱敏。读不出来就返回空 dict。"""
    try:
        snapshot = config_module.snapshot()
    except Exception:  # noqa: BLE001
        return {}
    return redact(snapshot)


def _dumps(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return json.dumps(str(value), ensure_ascii=False)


class TraceStore:
    """一轮一条记录。所有 SQL 都在这里（项目铁律：SQL 只在 store/）。"""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._cursor() as conn:
            conn.executescript(_SCHEMA)
            self._migrate(conn)

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """老库补列（幂等）：`tools_json` 是 2026-10-28 加的工具调用记录。"""
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(turn_trace_blob)")}
        if "tools_json" not in columns:
            conn.execute(
                "ALTER TABLE turn_trace_blob ADD COLUMN tools_json TEXT NOT NULL DEFAULT '[]'"
            )

    @contextlib.contextmanager
    def _cursor(self):
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------ 写
    def record(
        self,
        trace_id: str,
        chat_id: str,
        *,
        summary: dict[str, Any],
        blobs: dict[str, Any] | None = None,
        started_at: str | None = None,
        finished_at: str | None = None,
    ) -> str:
        """写一条 trace（汇总 + 大块）。重复 trace_id 直接报错，不静默覆盖。"""
        row = {name: summary.get(name) for name in _SUMMARY_FIELDS}
        row["status"] = row.get("status") or "ok"
        values = {
            "trace_id": str(trace_id),
            "chat_id": str(chat_id),
            "started_at": started_at or _now(),
            "finished_at": finished_at or _now(),
        }
        for name, value in row.items():
            # ⚠️ 列类型要对得上：整数列写 `""` 会变成文本 ''，
            #    API 那边 `int` 校验直接 500（踩过：TraceSummary 5 个字段报错）。
            if name in _INT_FIELDS:
                try:
                    values[name] = int(value or 0)
                except (TypeError, ValueError):
                    values[name] = 0
            elif name == "latency_ms":
                values[name] = None if value in (None, "") else float(value)
            else:
                values[name] = "" if value is None else str(value)
        columns = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        with self._cursor() as conn:
            try:
                conn.execute(
                    f"INSERT INTO turn_trace ({columns}) VALUES ({marks})",
                    tuple(values.values()),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"trace 已存在：{trace_id}") from exc
            payload = blobs or {}
            conn.execute(
                """INSERT OR REPLACE INTO turn_trace_blob
                   (trace_id, prompt_json, retrieval_json, working_set,
                    config_json, trim_json, bubbles_json, tools_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(trace_id),
                    _dumps(payload.get("prompt") or []),
                    _dumps(payload.get("retrieval") or []),
                    str(payload.get("working_set") or ""),
                    _dumps(payload.get("config") or {}),
                    _dumps(payload.get("trim") or {}),
                    _dumps(payload.get("bubbles") or []),
                    _dumps(payload.get("tools") or []),
                ),
            )
        return str(trace_id)

    def update_send(
        self, trace_id: str, *, bubbles: list[str] | None = None,
        status: str | None = None, stage: str | None = None,
    ) -> bool:
        """补写"实际发出去了什么"（发送发生在记忆层返回之后）。

        为什么不在 `record()` 里一次写全：发送是宿主的事，记忆层只管生成；
        先记录"生成了什么"，宿主发完再把"发出什么"补上 —— 两者都要如实。
        """
        sets, params = [], []
        if bubbles is not None:
            sets.append("bubble_count = ?")
            params.append(len(bubbles))
        if status:
            sets.append("status = ?")
            params.append(str(status))
        if stage is not None:
            sets.append("stage = ?")
            params.append(str(stage))
        if not sets:
            return False
        params.append(str(trace_id))
        with self._cursor() as conn:
            cur = conn.execute(
                f"UPDATE turn_trace SET {', '.join(sets)} WHERE trace_id = ?",
                tuple(params),
            )
            if bubbles:
                conn.execute(
                    "UPDATE turn_trace_blob SET bubbles_json = ? WHERE trace_id = ?",
                    (_dumps(list(bubbles)), str(trace_id)),
                )
            return cur.rowcount > 0

    # ------------------------------------------------------------ 读
    def list_traces(
        self, *, chat_id: str | None = None, status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """列表页用：**只读汇总表**，不碰 blob。"""
        where, params = [], []
        if chat_id:
            where.append("chat_id = ?")
            params.append(str(chat_id))
        if status:
            where.append("status = ?")
            params.append(str(status))
        sql = "SELECT * FROM turn_trace"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY started_at DESC, trace_id DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with self._cursor() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [dict(r) for r in rows]

    def get(self, trace_id: str, *, with_blobs: bool = True) -> dict[str, Any] | None:
        """详情/诊断包用：汇总 + （可选）大块。"""
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT * FROM turn_trace WHERE trace_id = ?", (str(trace_id),)
            ).fetchone()
            if row is None:
                return None
            item = dict(row)
            if with_blobs:
                blob = conn.execute(
                    "SELECT * FROM turn_trace_blob WHERE trace_id = ?",
                    (str(trace_id),),
                ).fetchone()
                item["blobs"] = self._decode_blob(dict(blob)) if blob else {}
        return item

    @staticmethod
    def _decode_blob(blob: dict[str, Any]) -> dict[str, Any]:
        def parse(text: Any, default: Any) -> Any:
            if not text:
                return default
            try:
                return json.loads(str(text))
            except json.JSONDecodeError:
                return str(text)

        return {
            "prompt": parse(blob.get("prompt_json"), []),
            "retrieval": parse(blob.get("retrieval_json"), []),
            "working_set": str(blob.get("working_set") or ""),
            "config": parse(blob.get("config_json"), {}),
            "trim": parse(blob.get("trim_json"), {}),
            "bubbles": parse(blob.get("bubbles_json"), []),
            "tools": parse(blob.get("tools_json"), []),
        }

    # ------------------------------------------------------------ 维护
    def cleanup(self, *, keep_days: int = 7, now: datetime | None = None) -> dict[str, int]:
        """清理过期 trace：**先删大块，汇总保留**。返回删了多少。"""
        days = max(0, int(keep_days))
        cutoff = ((now or datetime.now(timezone.utc)) - timedelta(days=days)).isoformat(
            timespec="seconds"
        )
        with self._cursor() as conn:
            blobs = conn.execute(
                """DELETE FROM turn_trace_blob WHERE trace_id IN (
                       SELECT trace_id FROM turn_trace WHERE started_at < ?)""",
                (cutoff,),
            ).rowcount
            # 汇总只保留一段时间（默认再留 3 倍），别让表无限长
            summary_cutoff = (
                (now or datetime.now(timezone.utc))
                - timedelta(days=days * 3)
            ).isoformat(timespec="seconds")
            rows = conn.execute(
                "DELETE FROM turn_trace WHERE started_at < ?", (summary_cutoff,)
            ).rowcount
        return {"blobs_deleted": int(blobs), "rows_deleted": int(rows)}

    def counts(self) -> dict[str, int]:
        with self._cursor() as conn:
            traces = conn.execute("SELECT COUNT(*) AS n FROM turn_trace").fetchone()["n"]
            blobs = conn.execute(
                "SELECT COUNT(*) AS n FROM turn_trace_blob"
            ).fetchone()["n"]
        return {"traces": int(traces), "blobs": int(blobs)}
