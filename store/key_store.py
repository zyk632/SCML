"""LLM API Key 管理（2026-10-28）。

**写在哪**：最简 → `.env` 的 `LLM_API_KEY`；运行时多 Key → 本表（管理 API
`llm.key.add` / `llm.key.switch` / `llm.key.remove`）。完整说明见
`docs/00_配置与数据写在哪.md`。

## 为什么需要
原来只有一个 `config.LLM_API_KEY`，写在 `.env` 里。换 Key 要改文件、重启，
而且页面看不到当前用的是哪个。这里加一个**本地密钥登记表**：
- 支持多 Key（主用 / 备用 / 测试号）；
- 切换后**新创建的 LLM 客户端立刻用新 Key**（见 `llm.py`）；
- API 永远只返回**掩码**，不回显明文。

## 存储
落在全局运维库 `data/admin.db`，和用户登记表同库。SQL 只在这里。
"""
from __future__ import annotations

import contextlib
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_keys (
    key_id     TEXT PRIMARY KEY,
    label      TEXT NOT NULL,
    provider   TEXT NOT NULL DEFAULT 'deepseek',
    base_url   TEXT NOT NULL DEFAULT '',
    api_key    TEXT NOT NULL,
    active     INTEGER NOT NULL DEFAULT 0,
    note       TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _resolve_db(path: str | Path | None = None) -> Path:
    if path:
        return Path(path)
    from store.paths import admin_db

    return admin_db()


def mask_key(key: str) -> str:
    """掩码：`sk-…1234`。短 Key 直接全掩，不泄露长度以外信息。"""
    text = str(key or "")
    if len(text) <= 8:
        return "****"
    return f"{text[:3]}…{text[-4:]}"


class KeyStore:
    """LLM Key 登记表。所有 SQL 都在这里（项目铁律：SQL 只在 store/）。"""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = _resolve_db(db_path)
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

    def _view(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "key_id": str(row["key_id"]),
            "label": str(row["label"]),
            "provider": str(row["provider"]),
            "base_url": str(row["base_url"] or ""),
            "masked": mask_key(str(row["api_key"])),
            "active": bool(row["active"]),
            "note": str(row["note"] or ""),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

    def list(self) -> list[dict[str, Any]]:
        with self._cursor() as conn:
            rows = conn.execute(
                "SELECT * FROM llm_keys ORDER BY active DESC, created_at ASC"
            ).fetchall()
        return [self._view(row) for row in rows]

    def get(self, key_id: str) -> dict[str, Any] | None:
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT * FROM llm_keys WHERE key_id = ?", (str(key_id),)
            ).fetchone()
        return self._view(row) if row else None

    def active(self) -> dict[str, Any] | None:
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT * FROM llm_keys WHERE active = 1 LIMIT 1"
            ).fetchone()
        return self._view(row) if row else None

    def active_row(self) -> dict[str, Any] | None:
        """给 LLM 客户端用：返回**明文** Key 行（不进 API）。"""
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT * FROM llm_keys WHERE active = 1 LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    def add(
        self, *, label: str, key: str, provider: str = "deepseek",
        base_url: str = "", note: str = "", activate: bool = True,
    ) -> dict[str, Any]:
        clean_label = str(label or "").strip()
        clean_key = str(key or "").strip()
        if not clean_label:
            raise ValueError("label 不能为空")
        if not clean_key:
            raise ValueError("api_key 不能为空")
        key_id = uuid.uuid4().hex
        moment = _now()
        base = str(base_url or config.LLM_BASE_URL or "")
        with self._cursor() as conn:
            has_active = conn.execute(
                "SELECT 1 FROM llm_keys WHERE active = 1 LIMIT 1"
            ).fetchone()
            should_activate = activate and not has_active
            conn.execute(
                """INSERT INTO llm_keys
                   (key_id, label, provider, base_url, api_key, active, note,
                    created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (key_id, clean_label, str(provider or "deepseek"), base,
                 clean_key, 1 if should_activate else 0, str(note or ""),
                 moment, moment),
            )
        return self.get(key_id) or {}

    def switch(self, key_id: str) -> dict[str, Any]:
        key = str(key_id or "").strip()
        row = self.get(key)
        if not row:
            raise ValueError(f"没有这个 Key：{key}")
        moment = _now()
        with self._cursor() as conn:
            conn.execute("UPDATE llm_keys SET active = 0")
            conn.execute(
                "UPDATE llm_keys SET active = 1, updated_at = ? WHERE key_id = ?",
                (moment, key),
            )
        return self.get(key) or {}

    def remove(self, key_id: str) -> dict[str, Any]:
        key = str(key_id or "").strip()
        row = self.get(key)
        if not row:
            raise ValueError(f"没有这个 Key：{key}")
        was_active = bool(row["active"])
        moment = _now()
        with self._cursor() as conn:
            conn.execute("DELETE FROM llm_keys WHERE key_id = ?", (key,))
            if was_active:
                survivor = conn.execute(
                    "SELECT key_id FROM llm_keys ORDER BY created_at DESC LIMIT 1"
                ).fetchone()
                if survivor:
                    conn.execute(
                        "UPDATE llm_keys SET active = 1, updated_at = ? WHERE key_id = ?",
                        (moment, str(survivor["key_id"])),
                    )
        return {"removed_id": key, "was_active": was_active,
                "new_active_id": self.active()["key_id"] if self.active() else None}


def current_key() -> str:
    """LLM 客户端实际用的 Key：激活的 Key，没有就退回 `.env`（兼容旧配置）。"""
    try:
        row = KeyStore().active_row()
    except Exception:  # noqa: BLE001
        # 运维库不可用时不让聊天挂掉；退回 .env，并记一条日志。
        # 这不是"静默成功"：聊天还能用，只是 Key 切换功能暂时不可用。
        import sys
        print("[key_store] 警告：读不到 Key 登记表，退回 .env 的 LLM_API_KEY",
              file=sys.stderr)
        return str(getattr(config, "LLM_API_KEY", "") or "")
    if row:
        return str(row["api_key"] or "")
    return str(getattr(config, "LLM_API_KEY", "") or "")


def current_view() -> dict[str, str]:
    """给页面用的"当前生效 Key"概览（掩码 + 来源）。"""
    row = KeyStore().active()
    if row:
        return {
            "masked": str(row["masked"]),
            "label": str(row["label"]),
            "source": "key_store",
        }
    key = str(getattr(config, "LLM_API_KEY", "") or "")
    return {
        "masked": mask_key(key) if key else "未配置",
        "label": ".env",
        "source": "env" if key else "none",
    }
