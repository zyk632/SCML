"""工具（含 MCP）的登记与按用户覆盖（2026-10-28）。

## 和用户画像同一个套路

```
global（默认） → user（U003） → thread（某条话题线）
```

- 冲突按**特异性**取胜，不按时间；
- **没有这一行 = 继承上层**（这点和画像不同：画像的空值表示"显式清空"，
  工具这里用"有没有这一行"表达，因为 `enabled` 天然是三态）；
- `enabled=1/0` 覆盖，`config` 是这一层的参数覆盖（如搜索条数）。

## MCP

`mcp_server` 表登记外部 MCP 服务器：名字、启动命令/参数、传输方式、是否启用。
**默认全部停用** —— 拉一个陌生进程起来是可执行权限，不能默认开。

本轮只做"登记 + 默认列表 + 按用户开关"的存储与接口；
真正拉起 MCP 进程、`tools/list` 发现工具，是下一步（见 docs/设计/工具与MCP_2026-10-28.md）。
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tool_config (
    scope      TEXT NOT NULL,
    owner      TEXT NOT NULL DEFAULT '',
    tool       TEXT NOT NULL,
    enabled    INTEGER NOT NULL DEFAULT 0,
    config_json TEXT NOT NULL DEFAULT '{}',
    note       TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (scope, owner, tool)
);

CREATE TABLE IF NOT EXISTS mcp_server (
    name       TEXT PRIMARY KEY,
    label      TEXT NOT NULL DEFAULT '',
    transport  TEXT NOT NULL DEFAULT 'stdio',
    command    TEXT NOT NULL DEFAULT '',
    args_json  TEXT NOT NULL DEFAULT '[]',
    url        TEXT NOT NULL DEFAULT '',
    enabled    INTEGER NOT NULL DEFAULT 0,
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


class ToolStore:
    """工具覆盖 + MCP 登记的存储（SQL 只在这里）。"""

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

    # ------------------------------------------------------------ 工具覆盖
    def set(self, *, scope: str, owner: str, tool: str, enabled: bool,
            config: dict | None = None, note: str = "") -> dict[str, Any]:
        if scope not in {"global", "user", "thread"}:
            raise ValueError(f"scope 只能是 global/user/thread，收到 {scope}")
        if not str(tool or "").strip():
            raise ValueError("tool 不能为空")
        moment = _now()
        with self._cursor() as conn:
            conn.execute(
                """INSERT INTO tool_config
                   (scope, owner, tool, enabled, config_json, note, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(scope, owner, tool) DO UPDATE SET
                     enabled = excluded.enabled,
                     config_json = excluded.config_json,
                     note = excluded.note,
                     updated_at = excluded.updated_at""",
                (str(scope), str(owner or ""), str(tool), 1 if enabled else 0,
                 json.dumps(config or {}, ensure_ascii=False), str(note or ""),
                 moment),
            )
        return self.get_row(scope, owner, tool) or {}

    def remove(self, *, scope: str, owner: str, tool: str) -> bool:
        with self._cursor() as conn:
            cur = conn.execute(
                "DELETE FROM tool_config WHERE scope = ? AND owner = ? AND tool = ?",
                (str(scope), str(owner or ""), str(tool)),
            )
            return cur.rowcount > 0

    def get_row(self, scope: str, owner: str, tool: str) -> dict[str, Any] | None:
        with self._cursor() as conn:
            row = conn.execute(
                """SELECT * FROM tool_config
                   WHERE scope = ? AND owner = ? AND tool = ?""",
                (str(scope), str(owner or ""), str(tool)),
            ).fetchone()
        return self._view_row(row) if row else None

    def list_rows(self, *, scope: str | None = None,
                  owner: str | None = None) -> list[dict[str, Any]]:
        where, params = [], []
        if scope is not None:
            where.append("scope = ?")
            params.append(str(scope))
        if owner is not None:
            where.append("owner = ?")
            params.append(str(owner or ""))
        sql = "SELECT * FROM tool_config"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY scope, owner, tool"
        with self._cursor() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [self._view_row(row) for row in rows]

    @staticmethod
    def _view_row(row: sqlite3.Row) -> dict[str, Any]:
        try:
            config = json.loads(row["config_json"] or "{}")
        except json.JSONDecodeError:
            config = {}
        return {
            "scope": str(row["scope"]), "owner": str(row["owner"]),
            "tool": str(row["tool"]), "enabled": bool(row["enabled"]),
            "config": config if isinstance(config, dict) else {},
            "note": str(row["note"] or ""),
            "updated_at": str(row["updated_at"]),
        }

    # ------------------------------------------------------------ MCP 登记
    def upsert_mcp(self, *, name: str, label: str = "", transport: str = "stdio",
                   command: str = "", args: list[str] | None = None,
                   url: str = "", enabled: bool = False,
                   note: str = "") -> dict[str, Any]:
        clean = str(name or "").strip()
        if not clean:
            raise ValueError("MCP 名字不能为空")
        if transport not in {"stdio", "http"}:
            raise ValueError("transport 只能是 stdio/http")
        if transport == "stdio" and not str(command or "").strip():
            raise ValueError("stdio 方式必须给 command")
        if transport == "http" and not str(url or "").startswith("http"):
            raise ValueError("http 方式必须给 url")
        moment = _now()
        with self._cursor() as conn:
            conn.execute(
                """INSERT INTO mcp_server
                   (name, label, transport, command, args_json, url, enabled,
                    note, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(name) DO UPDATE SET
                     label = excluded.label, transport = excluded.transport,
                     command = excluded.command, args_json = excluded.args_json,
                     url = excluded.url, enabled = excluded.enabled,
                     note = excluded.note, updated_at = excluded.updated_at""",
                (clean, str(label or clean), str(transport), str(command or ""),
                 json.dumps(list(args or []), ensure_ascii=False), str(url or ""),
                 1 if enabled else 0, str(note or ""), moment, moment),
            )
        return self.get_mcp(clean) or {}

    def get_mcp(self, name: str) -> dict[str, Any] | None:
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT * FROM mcp_server WHERE name = ?", (str(name),)
            ).fetchone()
        return self._view_mcp(row) if row else None

    def list_mcp(self) -> list[dict[str, Any]]:
        with self._cursor() as conn:
            rows = conn.execute(
                "SELECT * FROM mcp_server ORDER BY enabled DESC, name"
            ).fetchall()
        return [self._view_mcp(row) for row in rows]

    def remove_mcp(self, name: str) -> bool:
        with self._cursor() as conn:
            cur = conn.execute("DELETE FROM mcp_server WHERE name = ?", (str(name),))
            return cur.rowcount > 0

    @staticmethod
    def _view_mcp(row: sqlite3.Row) -> dict[str, Any]:
        try:
            args = json.loads(row["args_json"] or "[]")
        except json.JSONDecodeError:
            args = []
        return {
            "name": str(row["name"]), "label": str(row["label"] or row["name"]),
            "transport": str(row["transport"]),
            "command": str(row["command"] or ""),
            "args": args if isinstance(args, list) else [],
            "url": str(row["url"] or ""),
            "enabled": bool(row["enabled"]),
            "note": str(row["note"] or ""),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }
