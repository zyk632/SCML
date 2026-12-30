"""主动消息的配置与状态（2026-11-02）。

## 两张表，两个职责

- `proactive_config`：**字段级继承**。和 `profile` 一样按 key 覆盖：
  global 是默认，user 只写它要改的那几个字段。页面上每个字段能显示
  「继承全局」还是「已覆盖」，也能"恢复继承"。
- `proactive_state`：**每个会话一行**。记住基准时间、偏移、下一次预定时刻、
  busy 标记、今天发了几次、连续几次没被回。

## 为什么状态要落库

- 服务重启后不能忘（否则重启一次就等于重新开始计时）；
- 控制台要能显示"下次最早什么时候"，不然用户没法判断它到底会不会来；
- 每次发送/丢弃都要留一行 `proactive_event`，否则调参全靠感觉。

## 默认值

`enabled=false`。**没打开就什么都不会发生**，包括 tick。
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS proactive_config (
    scope      TEXT NOT NULL CHECK (scope IN ('global','user')),
    owner_id   TEXT NOT NULL DEFAULT '',
    key        TEXT NOT NULL,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (scope, owner_id, key)
);

CREATE TABLE IF NOT EXISTS proactive_state (
    chat_id          TEXT PRIMARY KEY,
    owner_id         TEXT NOT NULL DEFAULT '',
    base_at          TEXT NOT NULL DEFAULT '',
    target_at        TEXT NOT NULL DEFAULT '',
    next_due_at      TEXT NOT NULL DEFAULT '',
    last_user_at     TEXT NOT NULL DEFAULT '',
    last_initiated_at TEXT NOT NULL DEFAULT '',
    last_send_at     TEXT NOT NULL DEFAULT '',
    unanswered       INTEGER NOT NULL DEFAULT 0,
    day              TEXT NOT NULL DEFAULT '',
    today_count      INTEGER NOT NULL DEFAULT 0,
    busy             INTEGER NOT NULL DEFAULT 0,
    busy_until       TEXT NOT NULL DEFAULT '',
    busy_set_at      TEXT NOT NULL DEFAULT '',
    paused_until     TEXT NOT NULL DEFAULT '',
    enabled          INTEGER NOT NULL DEFAULT 0,
    note             TEXT NOT NULL DEFAULT '',
    updated_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS proactive_event (
    event_id   TEXT PRIMARY KEY,
    chat_id    TEXT NOT NULL,
    kind       TEXT NOT NULL,
    detail     TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_proactive_event ON proactive_event(chat_id, created_at DESC);
"""

# 字段默认值：**所有可调项都在这里**，页面和文档都以它为准
DEFAULTS: dict[str, str] = {
    "enabled": "false",
    "quiet_start": "23:30",
    "quiet_end": "09:00",
    "daily_cap": "2",
    "offset_min": "30",
    "offset_max": "180",
    "busy_multiplier": "2.5",
    "busy_floor_min": "120",
    "busy_valid_hours": "12",
    "lookahead_min": "10",
    "jitter_min": "2",
    "jitter_max": "13",
    "near_poll_seconds": "60",
    "unanswered_cooldown_hours": "24",
    "unanswered_stop": "2",
    "restart_grace_min": "60",
}

_INT_KEYS = {"daily_cap", "offset_min", "offset_max", "busy_floor_min",
             "busy_valid_hours", "lookahead_min", "jitter_min", "jitter_max",
             "near_poll_seconds",
             "unanswered_cooldown_hours", "unanswered_stop", "restart_grace_min"}
_FLOAT_KEYS = {"busy_multiplier"}


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _db_path() -> Path:
    from store.paths import admin_db

    return admin_db()


class ProactiveStore:
    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path else _db_path()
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

    # ------------------------------------------------------------ 配置
    def set_config(self, key: str, value: str, *, scope: str = "global",
                   owner_id: str = "") -> dict[str, Any]:
        if key not in DEFAULTS:
            raise ValueError(f"未知配置项：{key}")
        if scope not in {"global", "user"}:
            raise ValueError("scope 只能是 global / user")
        if scope == "user" and not owner_id:
            raise ValueError("user 作用域必须给 owner_id")
        clean = str(value).strip()
        _check_value(key, clean)
        with self._cursor() as conn:
            conn.execute(
                """INSERT INTO proactive_config (scope, owner_id, key, value, updated_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(scope, owner_id, key) DO UPDATE SET
                     value = excluded.value, updated_at = excluded.updated_at""",
                (scope, str(owner_id), key, clean, _now()),
            )
        return {"key": key, "scope": scope, "owner": owner_id, "value": clean}

    def clear_config(self, key: str, *, scope: str = "global",
                     owner_id: str = "") -> bool:
        with self._cursor() as conn:
            cur = conn.execute(
                "DELETE FROM proactive_config WHERE scope = ? AND owner_id = ? AND key = ?",
                (scope, str(owner_id), key),
            )
            return cur.rowcount > 0

    def raw_config(self, *, owner_id: str = "") -> dict[str, dict[str, Any]]:
        """返回 {key: {value, source, scope}}，已按 global → user 合并。"""
        resolved: dict[str, dict[str, Any]] = {
            key: {"value": default, "source": "default", "scope": "default"}
            for key, default in DEFAULTS.items()
        }
        with self._cursor() as conn:
            for row in conn.execute(
                "SELECT * FROM proactive_config WHERE scope = 'global'"
            ):
                key = str(row["key"])
                if key in DEFAULTS:
                    resolved[key] = {"value": str(row["value"]), "source": "global",
                                     "scope": "global"}
            if owner_id:
                for row in conn.execute(
                    "SELECT * FROM proactive_config WHERE scope = 'user' AND owner_id = ?",
                    (str(owner_id),),
                ):
                    key = str(row["key"])
                    if key in DEFAULTS:
                        resolved[key] = {"value": str(row["value"]), "source": "user",
                                         "scope": "user"}
        return resolved

    def typed_config(self, *, owner_id: str = "") -> dict[str, Any]:
        """给调度器用的强类型视图。"""
        raw = self.raw_config(owner_id=owner_id)
        out: dict[str, Any] = {}
        for key, item in raw.items():
            value = item["value"]
            if key in _INT_KEYS:
                out[key] = int(float(value))
            elif key in _FLOAT_KEYS:
                out[key] = float(value)
            elif key == "enabled":
                out[key] = str(value).lower() in {"1", "true", "yes", "on"}
            elif key in {"quiet_start", "quiet_end"}:
                out[key] = str(value)
            else:
                out[key] = value
        out["_sources"] = {key: item["source"] for key, item in raw.items()}
        return out

    # ------------------------------------------------------------ 状态
    def get_state(self, chat_id: str) -> dict[str, Any] | None:
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT * FROM proactive_state WHERE chat_id = ?", (str(chat_id),)
            ).fetchone()
        return self._view_state(row) if row else None

    def ensure_state(self, chat_id: str, *, owner_id: str = "") -> dict[str, Any]:
        state = self.get_state(chat_id)
        if state:
            return state
        with self._cursor() as conn:
            conn.execute(
                """INSERT OR IGNORE INTO proactive_state
                   (chat_id, owner_id, updated_at) VALUES (?, ?, ?)""",
                (str(chat_id), str(owner_id), _now()),
            )
        return self.get_state(chat_id) or {}

    def update_state(self, chat_id: str, **fields: Any) -> dict[str, Any]:
        allowed = {
            "owner_id", "base_at", "target_at", "next_due_at", "last_user_at",
            "last_initiated_at", "last_send_at", "unanswered", "day",
            "today_count", "busy", "busy_until", "busy_set_at", "paused_until",
            "enabled", "note",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"未知状态字段：{sorted(unknown)}")
        self.ensure_state(chat_id, owner_id=str(fields.get("owner_id") or ""))
        assignments = ", ".join(f"{key} = ?" for key in fields)
        values = [1 if (key == "busy" and value) else 0
                  if key in {"busy", "enabled"} else value
                  for key, value in fields.items()]
        with self._cursor() as conn:
            conn.execute(
                f"UPDATE proactive_state SET {assignments}, updated_at = ? WHERE chat_id = ?",
                (*values, _now(), str(chat_id)),
            )
        return self.get_state(chat_id) or {}

    def list_states(self, *, limit: int = 100) -> list[dict[str, Any]]:
        with self._cursor() as conn:
            rows = conn.execute(
                "SELECT * FROM proactive_state ORDER BY updated_at DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
        return [self._view_state(row) for row in rows]

    @staticmethod
    def _view_state(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "chat_id": str(row["chat_id"]), "owner_id": str(row["owner_id"] or ""),
            "base_at": str(row["base_at"] or ""), "target_at": str(row["target_at"] or ""),
            "next_due_at": str(row["next_due_at"] or ""),
            "last_user_at": str(row["last_user_at"] or ""),
            "last_initiated_at": str(row["last_initiated_at"] or ""),
            "last_send_at": str(row["last_send_at"] or ""),
            "unanswered": int(row["unanswered"]), "day": str(row["day"] or ""),
            "today_count": int(row["today_count"]), "busy": bool(row["busy"]),
            "busy_until": str(row["busy_until"] or ""),
            "busy_set_at": str(row["busy_set_at"] or ""),
            "paused_until": str(row["paused_until"] or ""),
            "enabled": bool(row["enabled"]), "note": str(row["note"] or ""),
            "updated_at": str(row["updated_at"] or ""),
        }

    # ------------------------------------------------------------ 事件
    def log_event(self, chat_id: str, kind: str, detail: dict[str, Any] | None = None) -> None:
        from uuid import uuid4

        with self._cursor() as conn:
            conn.execute(
                """INSERT INTO proactive_event (event_id, chat_id, kind, detail, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (uuid4().hex[:12], str(chat_id), str(kind),
                 json.dumps(detail or {}, ensure_ascii=False), _now()),
            )

    def list_events(self, *, chat_id: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        sql = "SELECT * FROM proactive_event"
        params: list[Any] = []
        if chat_id:
            sql += " WHERE chat_id = ?"
            params.append(str(chat_id))
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with self._cursor() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        out = []
        for row in rows:
            try:
                detail = json.loads(row["detail"] or "{}")
            except json.JSONDecodeError:
                detail = {}
            out.append({"event_id": str(row["event_id"]), "chat_id": str(row["chat_id"]),
                        "kind": str(row["kind"]), "detail": detail,
                        "created_at": str(row["created_at"])})
        return out


def _check_value(key: str, value: str) -> None:
    """配置校验：宁可在写入时炸，也不要让调度器拿着脏值跑。"""
    if key in _INT_KEYS:
        try:
            number = int(value)
        except ValueError as exc:
            raise ValueError(f"{key} 需要整数，收到 {value!r}") from exc
        if number < 0:
            raise ValueError(f"{key} 不能为负")
    if key in _FLOAT_KEYS:
        try:
            float(value)
        except ValueError as exc:
            raise ValueError(f"{key} 需要数字，收到 {value!r}") from exc
    if key in {"quiet_start", "quiet_end"}:
        try:
            hour, minute = value.split(":")
            if not (0 <= int(hour) <= 23 and 0 <= int(minute) <= 59):
                raise ValueError
        except (ValueError, AttributeError) as exc:
            raise ValueError(f"{key} 需要 HH:MM，收到 {value!r}") from exc
    if key == "enabled" and value.lower() not in {"true", "false", "1", "0"}:
        raise ValueError("enabled 只能是 true/false")
