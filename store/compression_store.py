"""对话内压缩的持久化：游标 + 上下文页（2026-10-23）。

设计来源：`对话内压缩设计.md` 第四节。

物理上用同一张 SQLite 库（WAL 已开），不引 IPC：

    compress_cursor  —— 每个会话压到第几条（按会话内 L0 消息序号）
    context_pages    —— 压缩好的上下文页（from_seq/to_seq + source_refs）

## 为什么页必须连续

`build_context` 只在页**从 seq=1 连续覆盖**时才用；中间缺一段就放弃压缩页，
继续用原文。理由：模型看到的历史有缺口，会把缺口当成“没发生过”，
然后重复已经做过的事（用户对自我矛盾极敏感）。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")


_SCHEMA = """
CREATE TABLE IF NOT EXISTS compress_cursor (
    session_id TEXT PRIMARY KEY,
    last_seq   INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS context_pages (
    id           TEXT PRIMARY KEY,
    session_id   TEXT NOT NULL,
    from_seq     INTEGER NOT NULL,
    to_seq       INTEGER NOT NULL,
    summary      TEXT NOT NULL,
    source_refs  TEXT,
    principle    TEXT,
    created_at   TEXT NOT NULL,
    token_est    INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_page_session ON context_pages(session_id, from_seq);
CREATE UNIQUE INDEX IF NOT EXISTS idx_page_range
    ON context_pages(session_id, from_seq, to_seq);
"""


class CompressionStore:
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

    def cursor(self, session_id: str) -> int:
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT last_seq FROM compress_cursor WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        return int(row["last_seq"]) if row else 0

    def advance_cursor(self, session_id: str, seq: int) -> None:
        with self._cursor() as conn:
            conn.execute(
                """INSERT INTO compress_cursor(session_id, last_seq, updated_at)
                   VALUES (?, ?, ?)
                   ON CONFLICT(session_id) DO UPDATE SET
                     last_seq = MAX(last_seq, excluded.last_seq),
                     updated_at = excluded.updated_at""",
                (session_id, int(seq), _now_iso()),
            )

    def add_page(
        self,
        session_id: str,
        from_seq: int,
        to_seq: int,
        summary: str,
        source_refs: list[str] | None = None,
        principle: str | None = None,
        token_est: int = 0,
    ) -> str:
        """写一页；同区间重复写是幂等的（唯一索引 + 返回已有 id）。"""
        with self._cursor() as conn:
            existing = conn.execute(
                """SELECT id FROM context_pages
                   WHERE session_id = ? AND from_seq = ? AND to_seq = ?""",
                (session_id, int(from_seq), int(to_seq)),
            ).fetchone()
            if existing:
                return str(existing["id"])
            page_id = str(uuid.uuid4())
            conn.execute(
                """INSERT INTO context_pages
                   (id, session_id, from_seq, to_seq, summary, source_refs,
                    principle, created_at, token_est)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    page_id, session_id, int(from_seq), int(to_seq),
                    summary,
                    json.dumps(list(source_refs or []), ensure_ascii=False),
                    principle, _now_iso(), int(token_est),
                ),
            )
        return page_id

    def pages(self, session_id: str) -> list[dict[str, Any]]:
        with self._cursor() as conn:
            rows = conn.execute(
                """SELECT * FROM context_pages WHERE session_id = ?
                   ORDER BY from_seq ASC""",
                (session_id,),
            ).fetchall()
        out = []
        for row in rows:
            data = dict(row)
            try:
                data["source_refs"] = json.loads(data.get("source_refs") or "[]")
            except json.JSONDecodeError:
                data["source_refs"] = []
            out.append(data)
        return out

    def covered_upto(self, session_id: str) -> int:
        pages = self.pages(session_id)
        return max((int(p["to_seq"]) for p in pages), default=0)

    def clear(self, session_id: str) -> None:
        """测试/重置用；生产不调用（压缩页是审计材料，不静默删）。"""
        with self._cursor() as conn:
            conn.execute("DELETE FROM context_pages WHERE session_id = ?", (session_id,))
            conn.execute("DELETE FROM compress_cursor WHERE session_id = ?", (session_id,))
