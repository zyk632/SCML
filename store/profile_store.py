"""用户画像（profile）：关于这个人的**事实**，一处真值、可继承、可锁定。

**写在哪**：运行时写本表用 `ProfileStore.set(...)`（或管理 API `profile.set` → service/ops.py）；
冷启动素材是 `docs/参考/用户画像_原子句.md` / 用户习惯手册.md（不会自动导入）。
完整说明见 `docs/00_配置与数据写在哪.md`。

## 和常驻规则（`standing_rule`）的区别

| | 规则 | 画像 |
|---|---|---|
| 内容 | **指令**："以后少用句号" | **事实**："叫示例用户""做游戏开发""凌晨活跃" |
| 注入 | 每轮全量（本来很短） | **按预算挑**（可能很多条） |
| 写错的后果 | 说话风格整体歪 | 说错一句话 |

所以两张表、两条注入通道，但页面上放在同一个"这个人"的页面里。

## 为什么不做成"记忆层"

见 `docs/设计/用户画像与常驻规则_2026-10-27.md`：每层各存一份必然双写双真值
（本项目在 `thread_id` 和 `seq` 上各踩过一次）。画像在这里是**物化视图**：
由 L0/L2 派生、可人工改、带 `source_refs` 回溯，只有这一份真值。

## 三层继承

```
global（owner=''） → user（owner='U003'） → thread（owner=<thread_id>）
```

- **冲突按特异性取胜**（thread > user > global），**不按 updated_at**
  —— 否则改一次全局就把个人设置冲掉了；
- 某一层的 `value` 为空字符串 = **显式清空**（切断继承），不是"没设置"；
- `locked=1` 的行：自动总结（`source='auto'`）**永远不许覆盖**。

## 注入

`render()` 产出三段（身份与关系 / 偏好与习惯 / 当前关注），
**硬上限 400 字、每条 ≤40 字**，超预算先丢"当前关注"（丢了不影响叫法），
最后才动"身份"（称呼丢了立刻露馅）。空段不渲染，全空则整块不出现。
"""

from __future__ import annotations

import contextlib
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import config

SECTIONS = ("identity", "preference", "context")
SECTION_TITLES = {
    "identity": "身份与关系",
    "preference": "偏好与习惯",
    "context": "当前关注",
}
# 预算紧张时**保住**的顺序（反过来读就是丢弃顺序：先丢当前关注，最后才动身份）
# ⚠️ 这里写错过一次：用 `len(_DROP_ORDER) - index` 算优先级，把"丢弃顺序"当成了
#    "保有顺序"，结果"当前关注"优先级最高、把预算吃光，称呼反而被丢了。
_KEEP_ORDER = ("identity", "preference", "context")

DEFAULT_MAX_CHARS = 400
DEFAULT_ITEM_CHARS = 40

_SCHEMA = """
CREATE TABLE IF NOT EXISTS profile (
    scope       TEXT NOT NULL,
    owner       TEXT NOT NULL DEFAULT '',
    section     TEXT NOT NULL,
    key         TEXT NOT NULL,
    value       TEXT NOT NULL DEFAULT '',
    source      TEXT NOT NULL DEFAULT 'human',
    locked      INTEGER NOT NULL DEFAULT 0,
    confidence  REAL NOT NULL DEFAULT 1.0,
    source_refs TEXT NOT NULL DEFAULT '',
    updated_at  TEXT NOT NULL,
    PRIMARY KEY (scope, owner, section, key)
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def resolve_path(path: str | Path | None = None) -> Path:
    """默认和用户登记表同一个库（`data/admin.db`）：画像属于"这个人"，不属于某条记忆。"""
    if path:
        return Path(path)
    data_dir = Path(getattr(config, "DATA_DIR", Path("data")))
    root = data_dir.parent if data_dir.name != "data" else data_dir
    return root / "admin.db"


def user_owner(key: str) -> str:
    """把 `U003` / `3` / `c2c:...` 统一成 `U003`（查不到就返回原样）。"""
    text = str(key or "").strip()
    if not text:
        return ""
    if text.upper().startswith("U") and text[1:].isdigit():
        return f"U{int(text[1:]):03d}"
    if text.isdigit():
        return f"U{int(text):03d}"
    try:
        from store.user_registry import UserRegistry

        row = UserRegistry().get(text)
        if row:
            return f"U{int(row['user_no']):03d}"
    except Exception:  # noqa: BLE001
        pass
    return text


class ProfileStore:
    """画像的读写与继承合并。所有 SQL 都在这里。"""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = resolve_path(db_path)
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

    # ------------------------------------------------------------ 写
    def set(self, *, scope: str, owner: str, section: str, key: str,
            value: str, source: str = "human", locked: bool | None = None,
            confidence: float = 1.0, source_refs: str = "") -> dict[str, Any]:
        """写一条画像。

        `locked=None` 时按来源推断（人工写默认锁定）。**自动来源不许改锁定行。**
        """
        if scope not in {"global", "user", "thread"}:
            raise ValueError(f"scope 只能是 global/user/thread，收到 {scope}")
        if section not in SECTIONS:
            raise ValueError(f"section 只能是 {SECTIONS}，收到 {section}")
        if not str(key or "").strip():
            raise ValueError("key 不能为空")
        if locked is None:
            locked = source == "human"
        existing = self.get_row(scope, owner, section, key)
        if existing and int(existing["locked"]) and source != "human":
            raise PermissionError(
                f"{scope}/{owner}/{section}/{key} 已被人锁定，自动来源不许覆盖"
            )
        with self._cursor() as conn:
            conn.execute(
                """INSERT INTO profile
                   (scope, owner, section, key, value, source, locked,
                    confidence, source_refs, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(scope, owner, section, key) DO UPDATE SET
                     value = excluded.value,
                     source = excluded.source,
                     locked = excluded.locked,
                     confidence = excluded.confidence,
                     source_refs = excluded.source_refs,
                     updated_at = excluded.updated_at""",
                (str(scope), str(owner), str(section), str(key), str(value),
                 str(source), 1 if locked else 0, float(confidence),
                 str(source_refs), _now()),
            )
        return self.get_row(scope, owner, section, key) or {}

    def remove(self, *, scope: str, owner: str, section: str, key: str) -> bool:
        with self._cursor() as conn:
            cur = conn.execute(
                """DELETE FROM profile
                   WHERE scope = ? AND owner = ? AND section = ? AND key = ?""",
                (str(scope), str(owner), str(section), str(key)),
            )
            return cur.rowcount > 0

    # ------------------------------------------------------------ 读
    def get_row(self, scope: str, owner: str, section: str, key: str) -> dict[str, Any] | None:
        with self._cursor() as conn:
            row = conn.execute(
                """SELECT * FROM profile
                   WHERE scope = ? AND owner = ? AND section = ? AND key = ?""",
                (str(scope), str(owner), str(section), str(key)),
            ).fetchone()
        return dict(row) if row else None

    def list_rows(self, *, scope: str | None = None,
                  owner: str | None = None) -> list[dict[str, Any]]:
        where, params = [], []
        if scope is not None:
            where.append("scope = ?")
            params.append(str(scope))
        if owner is not None:
            where.append("owner = ?")
            params.append(str(owner))
        sql = "SELECT * FROM profile"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY scope, owner, section, key"
        with self._cursor() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [dict(r) for r in rows]

    def effective(self, user: str, thread_id: str = "") -> dict[tuple[str, str], dict[str, Any]]:
        """按 global → user → thread 合并。返回 `{(section, key): row}`。

        ⚠️ 覆盖顺序**只看特异性**，不看时间：thread 永远压 user，user 永远压 global。
        值为空串表示"这一层显式清空"，会把继承来的那条删掉。
        """
        owner = user_owner(user)
        layers = [("global", ""), ("user", owner)]
        if thread_id:
            layers.append(("thread", str(thread_id)))
        merged: dict[tuple[str, str], dict[str, Any]] = {}
        for scope, layer_owner in layers:
            for row in self.list_rows(scope=scope, owner=layer_owner):
                slot = (str(row["section"]), str(row["key"]))
                if str(row.get("value") or "") == "":
                    merged.pop(slot, None)     # 显式清空
                    continue
                merged[slot] = row
        return merged

    def render(self, user: str, thread_id: str = "", *,
               max_chars: int = DEFAULT_MAX_CHARS,
               item_chars: int = DEFAULT_ITEM_CHARS) -> str:
        """渲染成一段可注入的画像块；没有内容时返回空串（整块不出现）。"""
        merged = self.effective(user, thread_id)
        if not merged:
            return ""
        # 先在预算里挑条目：按"丢弃顺序"的逆序（身份优先保住）
        priority = {section: len(_KEEP_ORDER) - index
                    for index, section in enumerate(_KEEP_ORDER)}
        items = sorted(
            merged.values(),
            key=lambda row: (
                priority.get(str(row["section"]), 0),
                float(row.get("confidence") or 0),
                str(row.get("updated_at") or ""),
            ),
            reverse=True,
        )
        header = "## 关于跟你聊天的这个人（他自己说过 / 你观察到的）\n"
        budget = max(0, int(max_chars) - len(header))
        kept: dict[str, list[str]] = {section: [] for section in SECTIONS}
        used = 0
        for row in items:
            section = str(row["section"])
            value = _shorten(str(row.get("value") or ""), int(item_chars))
            line = f"- {value}\n"
            # ⚠️ 段标题也要算进预算：只算 `- 值\n` 会超（踩过：432 > 400）
            header_cost = 0
            if not kept[section]:
                header_cost = len(f"\n### {SECTION_TITLES[section]}\n")
            if used + header_cost + len(line) > budget:
                continue
            kept[section].append(line)
            used += header_cost + len(line)
        blocks = []
        for section in SECTIONS:
            if not kept[section]:
                continue
            blocks.append(f"\n### {SECTION_TITLES[section]}\n" + "".join(kept[section]))
        if not blocks:
            return ""
        return header + "".join(blocks)


def _shorten(text: str, limit: int) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: max(0, limit - 1)] + "…"
