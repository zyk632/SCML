"""用户登记表：给每个 QQ 会话一个**人读序号** + 按用户覆盖设置（2026-10-27）。

## 为什么需要

用户原话：

> 你单个用户相关的记忆啊 人格啊什么的 最好都要支持单独修改 以来满足不同用户的需求
> 这样看的话 给每个用户分配一个单独的序列号是一件绕不开的事情了

技术上 `chat_id`（`c2c:...` / `group:...`）已经唯一且稳定，**程序用不着序号**。
但管理上必须有一个：`c2c:C01EC7253C19134FB64C57B00657C3D2` 人眼没法看，
列表里也没法说"这是第几个用户"。

所以这里只做两件事：

1. 第一次见到某个 `chat_id` 就分配 `user_no`（U001、U002…），并允许起备注名；
2. 存**按用户覆盖**的少量设置：`persona`（人格）、`extra_prompt`（本人补充要求）。

⚠️ 这个库是**全局运维库**（`data/admin.db`），不是某个用户的记忆库。
记忆/线/规则仍然在各自租户库里 —— 那里天然就是按用户隔离的。
"""

from __future__ import annotations

import contextlib
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_no      INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id      TEXT NOT NULL UNIQUE,
    alias        TEXT NOT NULL DEFAULT '',
    persona      TEXT NOT NULL DEFAULT '',
    extra_prompt TEXT NOT NULL DEFAULT '',
    note         TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def resolve_path(path: str | Path | None = None) -> Path:
    """默认 `data/admin.db`；`--db` 可以指到别处（测试用）。"""
    if path:
        return Path(path)
    data_dir = Path(getattr(config, "DATA_DIR", Path("data")))
    root = data_dir.parent if data_dir.name != "data" else data_dir
    return root / "admin.db"


class UserRegistry:
    """极简用户登记表。所有 SQL 都在这里（项目铁律：SQL 只在 store/）。"""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = resolve_path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._cursor() as conn:
            conn.executescript(_SCHEMA)
        self._adopt_stray_registries()

    @contextlib.contextmanager
    def _cursor(self):
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _adopt_stray_registries(self) -> int:
        """把散落在旧路径上的登记表并进来（幂等，只在发现时干活）。

        背景（2026-10-31）：服务进程的 `DATA_DIR` 是按用户的
        `data/users/<名字>`，早期几个模块拿它当数据根，于是同一个登记表被写成了
        `data/users/admin.db`、`data/users/default/admin.db` 好几份 ——
        控制台读 `data/admin.db`，当然看不到任何真实用户。

        这里把"兄弟路径上的 `users` 表"并进当前库：按 `chat_id` 去重，
        `user_no` 冲突就重新分配。原文件不动（留作证据，确认无误后可手工删）。
        """
        root = self.db_path.parent
        candidates = [
            root / "users" / "admin.db",
            root / "users" / "default" / "admin.db",
            root / "default" / "admin.db",
        ]
        adopted = 0
        adopted += self._backfill_from_tenants(root)
        for path in candidates:
            if not path.is_file() or path.resolve() == self.db_path.resolve():
                continue
            try:
                source = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
                source.row_factory = sqlite3.Row
                rows = source.execute("SELECT * FROM users").fetchall()
                source.close()
            except (sqlite3.Error, OSError):
                continue
            for row in rows:
                chat_id = str(row["chat_id"] or "").strip()
                if not chat_id or self.get(chat_id) is not None:
                    continue
                moment = _now()
                with self._cursor() as conn:
                    conn.execute(
                        """INSERT OR IGNORE INTO users
                           (chat_id, alias, persona, extra_prompt, note,
                            created_at, updated_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        (chat_id, str(row["alias"] or ""), str(row["persona"] or ""),
                         str(row["extra_prompt"] or ""), str(row["note"] or ""),
                         str(row["created_at"] or moment), str(row["updated_at"] or moment)),
                    )
                adopted += 1
        return adopted

    def _backfill_from_tenants(self, root: Path) -> int:
        """把"有库但没登记"的会话补进登记表。

        背景（2026-10-31）：`c2c_C01E…` 这个会话库有 48 条记忆，但登记表里没有它 ——
        因为它是**登记功能上线之前**建的库。于是控制台只显示 1 个用户，
        用户以为"三个用户怎么只剩一个"。

        租户名规则（`TenantRouter`）：`c2c:<openid>` → `c2c_<openid>`；
        `group:<openid>` → `group_<openid>`。这里反向还原并补登记。
        """
        users_dir = root / "users"
        if not users_dir.is_dir():
            return 0
        added = 0
        for directory in sorted(users_dir.iterdir()):
            if not directory.is_dir() or not (directory / "store.db").is_file():
                continue
            name = directory.name
            if name in {"default", "shared", "all"}:
                continue
            kind, sep, rest = name.partition("_")
            if not sep or kind not in {"c2c", "group"} or not rest:
                continue
            # 只有"建了库但一条记忆都没有"的租户不登记 —— 那是测试/误建的壳，
            # 登记进来会让控制台出现一堆空用户（2026-11-01 实测）。
            try:
                import sqlite3

                probe = sqlite3.connect(f"file:{directory / 'store.db'}?mode=ro", uri=True)
                count = probe.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
                probe.close()
            except sqlite3.Error:
                count = 0
            if not count:
                continue
            chat_id = f"{kind}:{rest}"
            if self.get(chat_id) is not None:
                continue
            moment = _now()
            with self._cursor() as conn:
                conn.execute(
                    """INSERT OR IGNORE INTO users
                       (chat_id, alias, persona, extra_prompt, note, created_at, updated_at)
                       VALUES (?, '', '', '', ?, ?, ?)""",
                    (chat_id, "从已有会话库补登记", moment, moment),
                )
            added += 1
        return added

    # ------------------------------------------------------------ 读
    def get(self, chat_id: str) -> dict[str, Any] | None:
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE chat_id = ?", (str(chat_id),)
            ).fetchone()
        return dict(row) if row else None

    def ensure(self, chat_id: str, *, alias: str = "") -> dict[str, Any]:
        """见到新会话就登记（幂等）。返回登记行。"""
        key = str(chat_id or "").strip()
        if not key:
            raise ValueError("chat_id 不能为空")
        existing = self.get(key)
        if existing:
            return existing
        moment = _now()
        with self._cursor() as conn:
            conn.execute(
                """INSERT OR IGNORE INTO users
                   (chat_id, alias, persona, extra_prompt, note, created_at, updated_at)
                   VALUES (?, ?, '', '', '', ?, ?)""",
                (key, str(alias or ""), moment, moment),
            )
        return self.get(key) or {}

    def list_users(self) -> list[dict[str, Any]]:
        with self._cursor() as conn:
            rows = conn.execute(
                "SELECT * FROM users ORDER BY user_no ASC"
            ).fetchall()
        return [dict(r) for r in rows]

    def find(self, key: str) -> dict[str, Any] | None:
        """按 `U003` / `3` / 完整 chat_id 找一条（页面输入框用）。"""
        text = str(key or "").strip()
        if not text:
            return None
        if text.upper().startswith("U"):
            text = text[1:]
        if text.isdigit():
            with self._cursor() as conn:
                row = conn.execute(
                    "SELECT * FROM users WHERE user_no = ?", (int(text),)
                ).fetchone()
            return dict(row) if row else None
        return self.get(text)

    # ------------------------------------------------------------ 写
    def update(self, chat_id: str, **fields: Any) -> dict[str, Any]:
        """改 alias / persona / extra_prompt / note。空字符串表示"清空/回到默认"。"""
        allowed = {"alias", "persona", "extra_prompt", "note"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"不能改这些字段：{sorted(unknown)}")
        self.ensure(chat_id)
        if fields:
            sets = ", ".join(f"{name} = ?" for name in fields)
            params = [str(value or "") for value in fields.values()]
            params.extend([_now(), str(chat_id)])
            with self._cursor() as conn:
                conn.execute(
                    f"UPDATE users SET {sets}, updated_at = ? WHERE chat_id = ?",
                    tuple(params),
                )
        return self.get(chat_id) or {}

    def label(self, chat_id: str) -> str:
        """给人看的标签：`U003·小林`；没登记过就退回 chat_id 尾巴。"""
        row = self.get(chat_id)
        if not row:
            return str(chat_id)
        name = row.get("alias") or ""
        return f"U{int(row['user_no']):03d}" + (f"·{name}" if name else "")
