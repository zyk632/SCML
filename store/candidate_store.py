"""提示词候选（2026-11-01）。

子智能体**不直接改提示词**：它只写这里，人审之后才生效。

为什么单独一张表：
- 候选要能带着**证据**（哪几轮表现不好）一起被审；
- 拒绝也是数据（§34.3：分歧积累到一定数量才调规则，防单次偏好过拟合）；
- 接受后要能追到"是谁、什么时候、基于哪次运行"接受的。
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
CREATE TABLE IF NOT EXISTS prompt_candidate (
    candidate_id TEXT PRIMARY KEY,
    kind         TEXT NOT NULL CHECK (kind IN ('rule_new','rule_update')),
    target       TEXT NOT NULL,
    before_text  TEXT NOT NULL DEFAULT '',
    after_text   TEXT NOT NULL,
    reason       TEXT NOT NULL DEFAULT '',
    evidence     TEXT NOT NULL DEFAULT '[]',
    confidence   REAL NOT NULL DEFAULT 0.5,
    status       TEXT NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending','accepted','rejected')),
    run_id       TEXT NOT NULL DEFAULT '',
    reviewed_by  TEXT NOT NULL DEFAULT '',
    review_note  TEXT NOT NULL DEFAULT '',
    reviewed_at  TEXT,
    created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_candidate_status ON prompt_candidate(status, created_at DESC);
"""


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class CandidateStore:
    def __init__(self, db_path: str | Path | None = None) -> None:
        if db_path is None:
            from store.paths import admin_db

            db_path = admin_db()
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._cursor() as conn:
            conn.executescript(_SCHEMA)

    @contextlib.contextmanager
    def _cursor(self):
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def add(self, *, kind: str, target: str, after_text: str,
            before_text: str = "", reason: str = "",
            evidence: list[str] | None = None, confidence: float = 0.5,
            run_id: str = "") -> dict[str, Any] | None:
        """写一条候选。**同一目标 + 同一措辞**的待审候选已存在时不重复写。"""
        clean = " ".join(str(after_text or "").split())
        if not clean:
            return None
        with self._cursor() as conn:
            exists = conn.execute(
                "SELECT candidate_id FROM prompt_candidate "
                "WHERE status = 'pending' AND target = ? AND after_text = ?",
                (str(target), clean),
            ).fetchone()
            if exists:
                return None
            candidate_id = uuid.uuid4().hex[:12]
            conn.execute(
                """INSERT INTO prompt_candidate
                   (candidate_id, kind, target, before_text, after_text, reason,
                    evidence, confidence, status, run_id, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)""",
                (candidate_id, str(kind), str(target), str(before_text or ""), clean,
                 str(reason or ""), json.dumps(list(evidence or []), ensure_ascii=False),
                 float(confidence), str(run_id or ""), _now()),
            )
        return self.get(candidate_id)

    def get(self, candidate_id: str) -> dict[str, Any] | None:
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT * FROM prompt_candidate WHERE candidate_id = ?",
                (str(candidate_id),),
            ).fetchone()
        return self._view(row) if row else None

    def list(self, *, status: str = "pending", limit: int = 50) -> list[dict[str, Any]]:
        sql = "SELECT * FROM prompt_candidate"
        params: list[Any] = []
        if status:
            sql += " WHERE status = ?"
            params.append(str(status))
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with self._cursor() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [self._view(row) for row in rows]

    def review(self, candidate_id: str, *, accept: bool,
               reviewed_by: str = "human", note: str = "") -> dict[str, Any] | None:
        with self._cursor() as conn:
            conn.execute(
                """UPDATE prompt_candidate
                   SET status = ?, reviewed_by = ?, review_note = ?, reviewed_at = ?
                   WHERE candidate_id = ? AND status = 'pending'""",
                ("accepted" if accept else "rejected", str(reviewed_by),
                 str(note or ""), _now(), str(candidate_id)),
            )
        return self.get(candidate_id)

    @staticmethod
    def _view(row: sqlite3.Row) -> dict[str, Any]:
        try:
            evidence = json.loads(row["evidence"] or "[]")
        except json.JSONDecodeError:
            evidence = []
        return {
            "candidate_id": str(row["candidate_id"]),
            "kind": str(row["kind"]), "target": str(row["target"]),
            "before_text": str(row["before_text"] or ""),
            "after_text": str(row["after_text"]),
            "reason": str(row["reason"] or ""),
            "evidence": evidence if isinstance(evidence, list) else [],
            "confidence": float(row["confidence"]),
            "status": str(row["status"]), "run_id": str(row["run_id"] or ""),
            "reviewed_by": str(row["reviewed_by"] or ""),
            "review_note": str(row["review_note"] or ""),
            "reviewed_at": row["reviewed_at"],
            "created_at": str(row["created_at"]),
        }
