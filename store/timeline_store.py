"""跨会话时间线的持久化（2026-10-23）。

一张小表：每条 L2 卡在“什么时间、属于哪个会话”有一个事件位置。
用途不是替代检索，而是回答“上次说到哪 / 最近我们聊了什么”。

## 为什么单独一张表

L2 卡的 `created_at` 是**巩固时间**，不是对话发生时间；
`source_refs` 指回 L0，才能拿到真实时间与会话。
时间线把这两件事在写入时算好，查询时不用反复 join。
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")


_SCHEMA = """
CREATE TABLE IF NOT EXISTS timeline_events (
    condensed_id TEXT PRIMARY KEY,
    event_at     TEXT NOT NULL,
    session_id   TEXT,
    summary      TEXT NOT NULL,
    source_refs  TEXT,
    principle    TEXT,
    created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_timeline_at ON timeline_events(event_at);
CREATE INDEX IF NOT EXISTS idx_timeline_session ON timeline_events(session_id);
"""


class TimelineStore:
    def __init__(self, db_path: str | Path | None = None) -> None:
        from config import LOG_DB_PATH

        self.db_path = Path(db_path or LOG_DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._cursor() as conn:
            conn.executescript(_SCHEMA)

    @contextmanager
    def _cursor(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def upsert(
        self,
        condensed_id: str,
        event_at: str,
        session_id: str | None,
        summary: str,
        source_refs: list[str] | None = None,
        principle: str | None = None,
    ) -> None:
        with self._cursor() as conn:
            conn.execute(
                """INSERT INTO timeline_events
                   (condensed_id, event_at, session_id, summary, source_refs, principle, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(condensed_id) DO UPDATE SET
                     event_at = excluded.event_at,
                     session_id = excluded.session_id,
                     summary = excluded.summary,
                     source_refs = excluded.source_refs,
                     principle = excluded.principle""",
                (
                    condensed_id, event_at, session_id, summary,
                    json.dumps(list(source_refs or []), ensure_ascii=False),
                    principle, _now_iso(),
                ),
            )

    def recent(self, limit: int = 8) -> list[dict[str, Any]]:
        with self._cursor() as conn:
            rows = conn.execute(
                "SELECT * FROM timeline_events ORDER BY event_at DESC LIMIT ?",
                (max(0, int(limit)),),
            ).fetchall()
        out = []
        for row in rows:
            data = dict(row)
            try:
                data["source_refs"] = json.loads(data.get("source_refs") or "[]")
            except json.JSONDecodeError:
                data["source_refs"] = []
            out.append(data)
        return list(reversed(out))        # 较早 → 较近

    def delete_missing(self, active_ids: set[str]) -> int:
        """删除已失效来源（L2 被拒绝/删除）派生的事件（审计 P1-3）。"""
        active = {str(x) for x in active_ids if x}
        with self._cursor() as conn:
            if not active:
                cur = conn.execute("DELETE FROM timeline_events")
                return int(cur.rowcount or 0)
            placeholders = ", ".join("?" for _ in active)
            cur = conn.execute(
                f"DELETE FROM timeline_events WHERE condensed_id NOT IN ({placeholders})",
                tuple(sorted(active)),
            )
            return int(cur.rowcount or 0)

    def count(self) -> int:
        with self._cursor() as conn:
            return int(conn.execute(
                "SELECT COUNT(*) AS n FROM timeline_events"
            ).fetchone()["n"])
