"""管理写操作的**台账**（operation）：谁、什么时候、对谁、为什么、改了什么、结果。

## 为什么要有

管理页面里"停服一个人""改一条参数""合并两条线"这些动作，出问题时必须能回答
四个问题：**谁做的、什么时候、动了哪个对象、原来是什么**。
散在各个 CLI 里各写一遍，一定会有一路漏掉 —— 所以所有写操作都进同一张表。

## 关键设计

- **幂等键唯一**：页面重复点击、网络重试都不会执行两遍。同 key 同内容 → 返回原操作；
  同 key 不同内容 → **报冲突**（不是覆盖，也不是新建）。
- **状态机**：`queued → running → succeeded/failed/cancelled/timed_out/interrupted`。
  允许 `waiting_confirmation`（危险操作先 dry-run）。
- **只追加不修改历史**：`before/after` 是文本快照，写进去就不再改。
- SQL 只出现在这里（项目铁律：SQL 只在 store/）。
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS operation (
    operation_id   TEXT PRIMARY KEY,
    idempotency_key TEXT UNIQUE,
    op_type        TEXT NOT NULL,
    target         TEXT NOT NULL DEFAULT '',
    requested_by   TEXT NOT NULL DEFAULT '',
    reason         TEXT NOT NULL DEFAULT '',
    payload_json   TEXT NOT NULL DEFAULT '{}',
    before_json    TEXT NOT NULL DEFAULT '',
    after_json     TEXT NOT NULL DEFAULT '',
    result_json    TEXT NOT NULL DEFAULT '',
    status         TEXT NOT NULL DEFAULT 'queued',
    stage          TEXT NOT NULL DEFAULT '',
    error          TEXT NOT NULL DEFAULT '',
    dry_run        INTEGER NOT NULL DEFAULT 0,
    preview_hash   TEXT NOT NULL DEFAULT '',
    preview_result_hash TEXT NOT NULL DEFAULT '',
    expires_at     TEXT,
    confirmed_at   TEXT,
    created_at     TEXT NOT NULL,
    started_at     TEXT,
    finished_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_op_created ON operation(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_op_status ON operation(status, created_at);
"""

STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_WAITING = "waiting_confirmation"
STATUS_OK = "succeeded"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"
STATUS_TIMEOUT = "timed_out"
STATUS_INTERRUPTED = "interrupted"

_TERMINAL = {STATUS_OK, STATUS_FAILED, STATUS_CANCELLED, STATUS_TIMEOUT, STATUS_INTERRUPTED}


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _dumps(value: Any) -> str:
    if value in (None, ""):
        return ""
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return json.dumps(str(value), ensure_ascii=False)


class OpsStore:
    """操作的持久化台账（`data/ops.db`，全局，不跟租户库走）。"""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._cursor() as conn:
            conn.executescript(_SCHEMA)
            self._migrate(conn)

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """给老库补列（**幂等**：只加缺的，不重建表）。"""
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(operation)")}
        for name, ddl in (
            ("preview_hash", "TEXT NOT NULL DEFAULT ''"),
            ("preview_result_hash", "TEXT NOT NULL DEFAULT ''"),
            ("expires_at", "TEXT"),
            ("confirmed_at", "TEXT"),
        ):
            if name not in columns:
                conn.execute(f"ALTER TABLE operation ADD COLUMN {name} {ddl}")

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
    def create(
        self,
        op_type: str,
        *,
        target: str = "",
        requested_by: str = "user",
        reason: str = "",
        payload: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """建一条操作。**同 key 同内容 → 返回已有那条；同 key 不同内容 → 报冲突。**"""
        payload_json = _dumps(payload or {})
        key = str(idempotency_key or "").strip() or None
        if key:
            existing = self.get_by_key(key)
            if existing is not None:
                if str(existing["op_type"]) != str(op_type) or \
                        str(existing["payload_json"]) != payload_json:
                    raise ValueError(
                        f"幂等键 {key} 已经用过，但内容不同（原 {existing['op_type']}）"
                    )
                return existing
        operation_id = uuid.uuid4().hex[:16]
        with self._cursor() as conn:
            conn.execute(
                """INSERT INTO operation
                   (operation_id, idempotency_key, op_type, target, requested_by,
                    reason, payload_json, status, dry_run, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (operation_id, key, str(op_type), str(target), str(requested_by),
                 str(reason), payload_json, STATUS_QUEUED, 1 if dry_run else 0, _now()),
            )
        return self.get(operation_id) or {}

    def mark(self, operation_id: str, *, status: str | None = None,
             stage: str | None = None, error: str | None = None,
             before: Any = None, after: Any = None, result: Any = None,
             touch_start: bool = False, touch_finish: bool = False) -> None:
        sets, params = [], []
        if status is not None:
            sets.append("status = ?")
            params.append(str(status))
        if stage is not None:
            sets.append("stage = ?")
            params.append(str(stage))
        if error is not None:
            sets.append("error = ?")
            params.append(str(error))
        if before is not None:
            sets.append("before_json = ?")
            params.append(_dumps(before))
        if after is not None:
            sets.append("after_json = ?")
            params.append(_dumps(after))
        if result is not None:
            sets.append("result_json = ?")
            params.append(_dumps(result))
        if touch_start:
            sets.append("started_at = ?")
            params.append(_now())
        if touch_finish:
            sets.append("finished_at = ?")
            params.append(_now())
        if not sets:
            return
        params.append(str(operation_id))
        with self._cursor() as conn:
            conn.execute(
                f"UPDATE operation SET {', '.join(sets)} WHERE operation_id = ?",
                tuple(params),
            )

    def claim(self, operation_id: str, *, allow_waiting: bool = False) -> bool:
        """抢占执行权（原子）：只有把 queued（或待确认）改成 running 的才算抢到。"""
        statuses = (STATUS_QUEUED, STATUS_WAITING) if allow_waiting else (STATUS_QUEUED,)
        marks = ", ".join("?" for _ in statuses)
        with self._cursor() as conn:
            cur = conn.execute(
                f"""UPDATE operation SET status = ?, started_at = ?
                    WHERE operation_id = ? AND status IN ({marks})""",
                (STATUS_RUNNING, _now(), str(operation_id), *statuses),
            )
            return cur.rowcount > 0

    def set_preview(self, operation_id: str, *, preview_hash: str,
                    result_hash: str, expires_at: str) -> None:
        """记下这次预检的指纹与有效期（确认时必须对得上）。"""
        with self._cursor() as conn:
            conn.execute(
                """UPDATE operation SET preview_hash = ?, preview_result_hash = ?,
                       expires_at = ?, status = ? WHERE operation_id = ?""",
                (str(preview_hash), str(result_hash), str(expires_at),
                 STATUS_WAITING, str(operation_id)),
            )

    def mark_confirmed(self, operation_id: str) -> None:
        with self._cursor() as conn:
            conn.execute(
                "UPDATE operation SET confirmed_at = ? WHERE operation_id = ?",
                (_now(), str(operation_id)),
            )

    # ------------------------------------------------------------ 读
    def get(self, operation_id: str) -> dict[str, Any] | None:
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT * FROM operation WHERE operation_id = ?", (str(operation_id),)
            ).fetchone()
        return dict(row) if row else None

    def get_by_key(self, key: str) -> dict[str, Any] | None:
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT * FROM operation WHERE idempotency_key = ?", (str(key),)
            ).fetchone()
        return dict(row) if row else None

    def list_ops(self, *, status: str | None = None, op_type: str | None = None,
                 limit: int = 50) -> list[dict[str, Any]]:
        where, params = [], []
        if status:
            where.append("status = ?")
            params.append(str(status))
        if op_type:
            where.append("op_type = ?")
            params.append(str(op_type))
        sql = "SELECT * FROM operation"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY created_at DESC, operation_id DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with self._cursor() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [dict(r) for r in rows]

    def unfinished(self) -> list[dict[str, Any]]:
        """还没结束的操作（启动时对账用：running 的很可能是上次崩了）。"""
        marks = ", ".join("?" for _ in (STATUS_QUEUED, STATUS_RUNNING, STATUS_WAITING))
        with self._cursor() as conn:
            rows = conn.execute(
                f"SELECT * FROM operation WHERE status IN ({marks})"
                " ORDER BY created_at ASC",
                (STATUS_QUEUED, STATUS_RUNNING, STATUS_WAITING),
            ).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def is_terminal(status: str) -> bool:
        return str(status) in _TERMINAL
