"""LLM 调用结果缓存。

## 为什么需要（这次调研最有价值的一条，见 `任务恢复调研.md` 第五节）

Temporal 那类持久化执行平台的核心手法是：**把副作用变成"可重放的活动"** ——
活动的结果被记进工作流历史，重放时**直接取历史结果，不再真的执行一次**。

我们照抄这个思路，但简化成：**LLM 调用的结果按"调用指纹"存表**，
重跑时先查表，命中就直接用。

## 它解决什么问题

| 问题 | 不缓存时 | 缓存后 |
|---|---|---|
| **崩溃重跑白花钱** | 那次调用已经付过钱，重跑再付一次 | 命中缓存，不再调 API |
| 调试不可复现 | 同一个输入每次输出不同 | 同输入同输出 |
| 幂等 | 每次调用都是新副作用 | 调用变成"取值" |

## 一个反直觉但重要的细节：**节点内部的副作用没有检查点**

实测（`任务恢复调研.md` 第三节）：

| 崩在哪 | 会不会重做 |
|---|---|
| 节点**之间** | ✅ 检查点管住了，不会重做 |
| 节点**内部**（LLM 调到一半） | ❌ **会重做** —— 检查点没有节点内部的状态 |

所以**缓存不是优化，是必须的**。缺了它，"崩溃重跑"就等于重复计费。

## 指纹怎么算

    fingerprint = sha256(调用类型 + 提示词全文 + 模型名 + 额外参数)

**把提示词全文算进去**（不是只算"节点名"）：
提示词一改，指纹就变，旧缓存自动失效 —— 不需要手写版本号、不会误用过期结果。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_cache (
    fingerprint TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    model       TEXT,
    response    TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    hits        INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_llm_kind ON llm_cache(kind, created_at);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def fingerprint(kind: str, prompt: str, model: str = "", **extra: Any) -> str:
    """算调用指纹。

    把 `kind` / `prompt` / `model` / `extra` 一起哈希 ——
    任何一项变了就是另一次调用，**旧缓存自动失效**，不需要手动版本管理。
    """
    blob = json.dumps(
        {"kind": kind, "prompt": prompt, "model": model,
         "extra": extra},
        ensure_ascii=False, sort_keys=True,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class LLMCache:
    """LLM 结果的持久缓存。所有 SQL 都在这里（存储单一出口）。"""

    def __init__(self, db_path: str | Path | None = None, enabled: bool | None = None):
        self.db_path = Path(db_path) if db_path is not None else config.LOG_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.enabled = config.LLM_CACHE_ON if enabled is None else bool(enabled)
        self.hits = 0
        self.misses = 0
        self._init()

    # ---------- 连接
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=config.SQLITE_TIMEOUT_S)
        conn.row_factory = sqlite3.Row
        return conn

    def _cursor(self):
        import contextlib

        @contextlib.contextmanager
        def _ctx():
            conn = self._connect()
            try:
                if config.SQLITE_WAL:
                    conn.execute("PRAGMA journal_mode=WAL")
                conn.execute(f"PRAGMA busy_timeout={int(config.SQLITE_TIMEOUT_S * 1000)}")
                conn.execute("PRAGMA synchronous=NORMAL")
                with conn:
                    yield conn
            finally:
                conn.close()

        return _ctx()

    def _init(self) -> None:
        with self._cursor() as conn:
            conn.executescript(_SCHEMA)

    # ---------- 读写
    def get(self, key: str) -> str | None:
        """查缓存。命中时把 hits 加一（用于看"缓存到底省了多少次调用"）。"""
        if not self.enabled:
            return None
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT response FROM llm_cache WHERE fingerprint = ?", (key,)
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE llm_cache SET hits = hits + 1 WHERE fingerprint = ?", (key,)
            )
        return str(row["response"])

    def put(self, key: str, kind: str, response: str, model: str = "") -> None:
        """写缓存。**重复写同一个指纹会覆盖**（保持幂等）。"""
        if not self.enabled:
            return
        with self._cursor() as conn:
            conn.execute(
                """INSERT INTO llm_cache (fingerprint, kind, model, response, created_at, hits)
                   VALUES (?, ?, ?, ?, ?, 0)
                   ON CONFLICT(fingerprint) DO UPDATE SET
                       response = excluded.response,
                       model = excluded.model""",
                (key, kind, model, response, _now_iso()),
            )

    def cached_call(
        self,
        kind: str,
        prompt: str,
        call,
        *,
        model: str = "",
        **extra: Any,
    ) -> tuple[str, bool]:
        """**带缓存地调用**。返回 `(结果, 是否命中缓存)`。

        `call` 是一个**零参数可调用**（只有真的需要调时才执行它）。
        这样"命中缓存就不调 LLM"是结构上的保证，不是靠调用方自觉。

        用法：
            text, hit = cache.cached_call("summarize", prompt, lambda: llm.complete(prompt))
            if hit: ...   # 这次没花钱
        """
        key = fingerprint(kind, prompt, model, **extra)
        cached = self.get(key)
        if cached is not None:
            self.hits += 1
            return cached, True

        self.misses += 1
        result = call()
        self.put(key, kind, result, model)
        return result, False

    # ---------- 统计与维护
    def stats(self) -> dict[str, int]:
        with self._cursor() as conn:
            total = int(conn.execute("SELECT COUNT(*) AS n FROM llm_cache").fetchone()["n"])
            hits = int(
                conn.execute("SELECT COALESCE(SUM(hits), 0) AS n FROM llm_cache").fetchone()["n"]
            )
        return {
            "entries": total,
            "hits": hits,
            "calls_this_run": self.misses,
            "hits_this_run": self.hits,
            "enabled": int(self.enabled),
        }

    def purge(self, keep_last: int = 0) -> int:
        """清缓存。`keep_last=0` 清空（改了提示词、发现缓存污染时用）。"""
        with self._cursor() as conn:
            if keep_last <= 0:
                cur = conn.execute("DELETE FROM llm_cache")
            else:
                cur = conn.execute(
                    """DELETE FROM llm_cache WHERE fingerprint NOT IN (
                           SELECT fingerprint FROM llm_cache
                           ORDER BY created_at DESC LIMIT ?)""",
                    (int(keep_last),),
                )
            return cur.rowcount
