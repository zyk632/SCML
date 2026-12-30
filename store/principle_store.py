"""原理候选存储。

规格来源：ARCHITECTURE 附录 C.8（跳层提取的产物要标 `extraction_path`）
+ 外部审查 P1-11（**我复核成立**）

## 为什么需要它（P1-11 的原文）

> 原理候选**只在内存里渲染**，没有持久化、审核状态、版本 ——
> **我文档里说"待人工确认"，但那套治理闭环并不存在**

具体现状（修之前）：`ConsolidationReport.new_principles` 把"本次新造的原理名"收集起来，
`report.lines()` 把它们打印出来，然后**随报告一起丢掉**。
下一次巩固再遇到同一个新原理名，又是"第一次见到"——
所以**没人能看见"这个名字反复出现"**，也就无从决定该不该把它收进主清单。

## 它是"有经验无原理"的唯一出口

用户 2026-10-15 指出的问题：**有的经验没有哲学上层**。
当时查出来的结论是：机制上已支持（`principle` 可以是 NULL，
`_expand_by_principle` 遇到空 principle 直接跳过），**缺的是"能抽象但没有合适原理"那一类的去处**：

    能抽象出原理的经验
        ├─ 有合适的原理       → 填 principle        ✅ 正常
        ├─ 没有合适的原理     → ？(A) 空着          → 检索不扩散（可能漏跨域连接）
        └─                     → ？(B) 硬填一个相近的 → ★ 假归纳（更糟）
    （单域适用、本就不该有原理的经验 → 空着是**正确**的）

`(A)` 就是本模块服务的对象：**不硬填，但记下来等人看**。
判定依据是"**同一个名字/近义名被反复提出来**"——这正是规格 C.5 说的
"L1 的成立条件是**可识别的重复**"用在候选治理上的形式。

## 为什么不是"提出来就自动进主清单"

`原理清单.md` 是**人工维护**的（规格要求原理名可被可靠标注且允许拒判）。
自动收编会让原理名漂移失控 —— 而 `by_principle` 是跨域桥接的分组键，
分组键一漂，等价类就悄悄断裂（**不报错**，只表现为"桥接效果差"）。
所以本模块只做"**记下来 + 数次数 + 可审核**"，收编动作仍然由人做。
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import config

# 候选状态（治理闭环的三个状态）
STATUS_PENDING = "pending"        # 待人工确认
STATUS_APPROVED = "approved"      # 已收进主清单（人工做的）
STATUS_REJECTED = "rejected"      # 明确不要（保留理由，防重复提）
ALL_STATUSES: tuple[str, ...] = (STATUS_PENDING, STATUS_APPROVED, STATUS_REJECTED)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS principle_candidate (
    id             TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    normalized     TEXT NOT NULL,
    aliases        TEXT,               -- JSON 数组：与它归一化的同义名
    occurrences    INTEGER DEFAULT 1,  -- 被提出过几次
    first_seen     TEXT NOT NULL,
    last_seen      TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'pending',
    reviewed_by    TEXT,
    reviewed_at    TEXT,
    reject_reason  TEXT,
    example_summary TEXT,              -- 一条触发它的浓缩摘要（人工审核要看上下文）
    meta           TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_cand_norm ON principle_candidate(normalized);
CREATE INDEX IF NOT EXISTS idx_cand_status ON principle_candidate(status);
"""


def _now_iso() -> str:
    """毫秒精度（与其它 store 一致）。"""
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")


class PrincipleCandidateStore:
    """原理候选表。承载"模型提议 → 人工确认"的治理闭环。"""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else config.LOG_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    # ------------------------------------------------------------ 连接
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=config.SQLITE_TIMEOUT_S)
        conn.row_factory = sqlite3.Row
        return conn

    @contextlib.contextmanager
    def _cursor(self) -> Iterator[sqlite3.Connection]:
        """显式 close —— `with sqlite3.connect(...)` 不关连接，Windows 会锁库。"""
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

    def _init(self) -> None:
        with self._cursor() as conn:
            conn.executescript(_SCHEMA)

    # ------------------------------------------------------------ 写入
    def propose(
        self,
        name: str,
        *,
        normalized: str | None = None,
        example_summary: str | None = None,
        meta: dict | None = None,
    ) -> tuple[str, int, bool]:
        """登记一个原理候选。返回 `(id, 累计出现次数, 是否新建)`。

        **同一个归一化名只占一行**，重复提出只累加 `occurrences` ——
        这正是"能被人看见它反复出现"的机制：次数就是该不该收编的依据。

        为什么按**归一化名**去重而不是原样名：
        同一原理会有"扬长避短" / "避实击虚"这类不同说法，
        按原样名去重会把它们拆成多行，于是**每一行都只有 1 次**，
        谁都不像"反复出现"——那这个机制就白做了。

        `normalized` 没传时用 `memory.principles.normalize`（与主清单同一把尺子）。
        """
        from memory.principles import normalize as _normalize

        clean = (name or "").strip()
        if not clean:
            raise ValueError("原理候选名不能为空")
        key = (normalized or "").strip() or _normalize(clean)
        if not key:
            raise ValueError(f"原理候选名归一化后为空：{name!r}")

        now = _now_iso()
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT id, occurrences, aliases FROM principle_candidate WHERE normalized = ?",
                (key,),
            ).fetchone()
            if row:
                existing = json.loads(row["aliases"] or "[]")
                if clean not in existing:
                    existing.append(clean)
                occurrences = int(row["occurrences"] or 0) + 1
                conn.execute(
                    """UPDATE principle_candidate
                       SET occurrences = ?, last_seen = ?, aliases = ?,
                           example_summary = COALESCE(?, example_summary),
                           meta = COALESCE(?, meta)
                       WHERE id = ?""",
                    (occurrences, now, json.dumps(existing, ensure_ascii=False),
                     example_summary or None,
                     json.dumps(meta, ensure_ascii=False) if meta else None,
                     row["id"]),
                )
                return str(row["id"]), occurrences, False

            new_id = str(uuid.uuid4())
            conn.execute(
                """INSERT INTO principle_candidate
                   (id, name, normalized, aliases, occurrences, first_seen, last_seen,
                    status, reviewed_by, reviewed_at, reject_reason, example_summary, meta)
                   VALUES (?, ?, ?, ?, 1, ?, ?, ?, NULL, NULL, NULL, ?, ?)""",
                (new_id, clean, key, json.dumps([clean], ensure_ascii=False),
                 now, now, STATUS_PENDING, example_summary or None,
                 json.dumps(meta, ensure_ascii=False) if meta else None),
            )
            return new_id, 1, True

    # ------------------------------------------------------------ 审核（人工）
    def approve(self, candidate_id: str, *, reviewed_by: str = "human") -> bool:
        """收进主清单（**由人调用** —— 本模块不自动收编）。"""
        return self._set_status(candidate_id, STATUS_APPROVED, reviewed_by)

    def reject(self, candidate_id: str, reason: str = "", *,
               reviewed_by: str = "human") -> bool:
        """明确不要。**保留理由**，免得同一个人被反复提出来。"""
        return self._set_status(candidate_id, STATUS_REJECTED, reviewed_by, reason)

    def _set_status(self, candidate_id: str, status: str, reviewed_by: str,
                    reason: str | None = None) -> bool:
        if status not in ALL_STATUSES:
            raise ValueError(f"status='{status}' 非法，只能是 {', '.join(ALL_STATUSES)}")
        with self._cursor() as conn:
            cur = conn.execute(
                """UPDATE principle_candidate
                   SET status = ?, reviewed_by = ?, reviewed_at = ?, reject_reason = ?
                   WHERE id = ?""",
                (status, reviewed_by, _now_iso(), reason, candidate_id),
            )
            return cur.rowcount > 0

    # ------------------------------------------------------------ 读取
    def get(self, candidate_id: str) -> dict | None:
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT * FROM principle_candidate WHERE id = ?", (candidate_id,)
            ).fetchone()
        return self._to_dict(row) if row else None

    def list_all(self, *, status: str | None = None, limit: int = 100) -> list[dict]:
        """列候选。默认按 `occurrences` 降序 —— **最该先看的排在前面**。"""
        sql = "SELECT * FROM principle_candidate"
        params: list[Any] = []
        if status:
            sql += " WHERE status = ?"
            params.append(status)
        sql += " ORDER BY occurrences DESC, last_seen DESC LIMIT ?"
        params.append(int(limit))
        with self._cursor() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [self._to_dict(r) for r in rows]

    def pending(self, limit: int = 100) -> list[dict]:
        """待人工确认的候选（**审核队列**）。"""
        return self.list_all(status=STATUS_PENDING, limit=limit)

    def count(self, *, status: str | None = None) -> int:
        sql = "SELECT COUNT(*) AS n FROM principle_candidate"
        params: tuple = ()
        if status:
            sql += " WHERE status = ?"
            params = (status,)
        with self._cursor() as conn:
            row = conn.execute(sql, params).fetchone()
        return int(row["n"])

    def stats(self) -> dict[str, int]:
        """按状态统计（第一眼要看的就是"积压了多少待审"）。"""
        with self._cursor() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS n FROM principle_candidate GROUP BY status"
            ).fetchall()
        out = {s: 0 for s in ALL_STATUSES}
        for row in rows:
            out[str(row["status"])] = int(row["n"])
        return out

    @staticmethod
    def _to_dict(row: sqlite3.Row | None) -> dict:
        if row is None:
            return {}
        data = dict(row)
        for key in ("aliases",):
            try:
                data[key] = json.loads(data.get(key) or "[]")
            except json.JSONDecodeError:
                data[key] = []
        if data.get("meta"):
            try:
                data["meta"] = json.loads(data["meta"])
            except json.JSONDecodeError:
                pass
        return data
