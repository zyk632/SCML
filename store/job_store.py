"""持久化任务队列（含租约 + 过期回收）。

## 为什么需要它

三处都要用它，所以先做：

| 用它做什么 | 依据 |
|---|---|
| **对话内压缩**（把上下文压成页） | `对话内压缩设计.md` |
| **巩固**（聚类 / 摘要 / 降噪 / 脱钩） | `巩固与并发架构.md` |
| **窗口内提取**（会话结束时的轻量巩固） | 规格 §4 P6 + 附录 I.2 |

## 核心设计：三层保障，缺一不可

崩溃恢复要三样东西配合，**只做一样都会漏**（见 `鲁棒性设计.md` 第三节）：

```
① 持久化 + 租约  → 进程崩了任务不丢（过期后自动回到待办）
② 乐观锁领取      → 两个进程抢同一任务只有一个成功
③ 幂等写入        → 租约过期 ≠ 那个进程死了，所以任务可能被跑两遍
                    → 靠 dedup_check / 结果缓存兜（不靠租约本身）
```

**②③ 都是在补 ① 的漏**：
- 没有 ② → 两个进程同时领同一个任务，白干两遍
- 没有 ③ → "慢但活着的进程"和"回收后重跑的进程"各写一条 → **重复数据**

## 一条容易搞错的事：租约过期 ≠ 进程死了

一个慢但活着的进程，租约可能刚过期，而它随后**成功完成了任务并写入结果**；
与此同时另一个进程已经把任务领走、也跑了一遍。

**这是"至少一次投递"的固有问题，租约本身解决不了。**
所以 `complete()` 只在**任务仍属于自己**时才标记完成；
而真正的防重落在写入侧（`dedup_check`）和 LLM 结果缓存上。

## 用法

    q = JobStore()
    job_id = q.enqueue("compress", {"session_id": "s-1"})

    # 工作进程循环
    job = q.claim("worker-1", ["compress"])     # 乐观锁领取
    if job:
        try:
            do_work(job["payload"])
            q.complete(job["id"], "worker-1")
        except Exception as exc:
            q.fail(job["id"], "worker-1", str(exc))

    # 任何进程启动时 / 定期调用：回收死掉的进程留下的任务
    recycled = q.recycle_expired()
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import config

# 任务状态
PENDING = "pending"
RUNNING = "running"
DONE = "done"
FAILED = "failed"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    payload     TEXT,
    status      TEXT NOT NULL DEFAULT 'pending',
    attempts    INTEGER DEFAULT 0,
    max_attempts INTEGER DEFAULT 3,
    owner       TEXT,
    lease_until TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    last_error  TEXT,
    dedup_key   TEXT
);
CREATE INDEX IF NOT EXISTS idx_job_pick  ON jobs(status, lease_until);
CREATE INDEX IF NOT EXISTS idx_job_kind  ON jobs(kind, status);
"""

# ⚠️ **部分**唯一索引（P1-2）：只对**未完成**的任务强制 dedup_key 唯一。
#
# 为什么必须是**部分**索引而不是全表唯一：
#     "已完成的任务可以再次入队"是既有语义（verify_jobs.py 第 5 节验的）——
#     同一个会话下次还会需要再压一遍。全表唯一会让第二次入队直接失败。
#
# 为什么用 `status IN ('pending','running')` 而不是 `status != 'done'`：
#     索引的 WHERE **必须只引用被索引表的列**，引用别的表或非确定性表达式会报错；
#     而 `IN (...)` 是确定性的、能让 SQLite 在仅这些行上建唯一约束。
#     一旦 status 变成 done/failed，该行就**不再受约束** —— 正是想要的。
#
# 这条索引把"先查后插"（check-then-act）变成**数据库层的原子保证**：
# 两个进程同时入队同一个 key，只有一个能成功，另一个撞唯一约束 → 返回已有 id。
_DEDUP_UNIQUE_INDEX = """
CREATE UNIQUE INDEX IF NOT EXISTS idx_job_dedup_unique
    ON jobs(kind, dedup_key)
    WHERE dedup_key IS NOT NULL AND status IN ('pending', 'running');
"""


def _now() -> datetime:
    return datetime.now(timezone.utc).astimezone()


def _iso(moment: datetime | None = None) -> str:
    """ISO 时间戳，**毫秒精度**。

    ⚠️ 第一版用了 `timespec="seconds"`（秒级），结果是**租约要晚最多 1 秒才生效**：
    领取时刻是 `19:06:00`，租约 = 那一秒 + 1 秒 = `19:06:01`；
    实际过 1.2 秒后"现在"还是 `19:06:01`，`lease_until < now` 不成立 → 回收不了。
    任务动辄几十秒时这 1 秒无所谓，但**判据不该有这种模糊** ——
    而且秒级精度让"短租约"的测试根本没法写。
    """
    return (moment or _now()).isoformat(timespec="milliseconds")


def _parse(text: str | None) -> datetime | None:
    """解析 ISO 时间。解析不出来返回 None（调用方按"永不新鲜"或"已过期"处理）。"""
    if not text:
        return None
    cleaned = text.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.astimezone()


class JobStore:
    """任务队列。所有 SQL 都在这个类里（CODINGSTANDARDS §二.2：存储单一出口）。"""

    def __init__(self, db_path: str | Path | None = None, lease_seconds: int | None = None):
        self.db_path = Path(db_path) if db_path is not None else config.LOG_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.lease_seconds = (
            int(lease_seconds) if lease_seconds is not None
            else config.JOB_LEASE_SECONDS
        )
        self._init()

    # ---------- 连接（与 log_store 同样的做法：显式 close，否则 Windows 会锁库）
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=config.SQLITE_TIMEOUT_S)
        conn.row_factory = sqlite3.Row
        return conn

    def _cursor(self):
        """开连接、用完保证关掉。见 `store/log_store.py` 里同名方法的说明：
        `with sqlite3.connect(...)` **不关闭连接**，Windows 上会锁住 .db 文件。"""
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
            # 迁移：老库（建这个索引之前建的）没有 dedup_key 列，先补上（P1-2）。
            cols = {r[1] for r in conn.execute("PRAGMA table_info(jobs)")}
            if "dedup_key" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN dedup_key TEXT")
            conn.executescript(_DEDUP_UNIQUE_INDEX)

    # ---------- 入队
    def enqueue(
        self,
        kind: str,
        payload: dict | None = None,
        *,
        max_attempts: int = 3,
        dedup_key: str | None = None,
    ) -> str:
        """投一个任务，返回任务 id。

        `dedup_key`：**同一个 key 不会重复入队**（已存在未完成的同 key 任务时直接返回它的 id）。
        为什么需要：扫描是周期性触发的（每 N 条、每 N 秒），
        没有去重的话会堆出一堆**做同一件事**的任务。

        ## ⚠️ 这里修的是 P1-2（外部审查提出，我复核成立）

        旧实现是**先查后插**（check-then-act）：

            existing = self.find_pending(kind, dedup_key)   # ← 两个进程都能查到"没有"
            if existing: return existing
            INSERT ...                                       # ← 于是两个都插进去

        两个进程同时入队同一个 key 时**都能通过检查**，结果堆出两个做同一件事的任务。
        而"周期性扫描 + 多进程 worker"正是本项目要支持的场景（`verify_multiprocess.py`），
        所以这不是理论问题。

        修法：把去重交给**数据库的部分唯一索引**（见 `_DEDUP_UNIQUE_INDEX`）——
        `INSERT` 撞唯一约束时再去查已有的 id 返回。`find_pending` 保留，
        但它的角色从"判据"降级为"撞车后找回 id 的手段"（也仍然给外部调用方用）。
        """
        if not kind:
            raise ValueError("任务类型不能为空")

        job_id = str(uuid.uuid4())
        stamp = _iso()
        payload_json = json.dumps(payload or {}, ensure_ascii=False)
        with self._cursor() as conn:
            try:
                conn.execute(
                    """INSERT INTO jobs (id, kind, payload, status, attempts, max_attempts,
                                         created_at, updated_at, dedup_key)
                       VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?)""",
                    (job_id, kind, payload_json, PENDING, int(max_attempts),
                     stamp, stamp, dedup_key),
                )
            except sqlite3.IntegrityError:
                # 撞上了"未完成的同 key 任务" → 返回**已有**那条的 id（幂等入队）
                if not dedup_key:
                    raise
                existing = self.find_pending(kind, dedup_key)
                if existing:
                    return existing
                # 撞了约束却查不到（比如刚好在这一刻被完成/删除）→ 重试一次
                conn.execute(
                    """INSERT INTO jobs (id, kind, payload, status, attempts, max_attempts,
                                         created_at, updated_at, dedup_key)
                       VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?)""",
                    (job_id, kind, payload_json, PENDING, int(max_attempts),
                     stamp, stamp, dedup_key),
                )
        return job_id

    def find_pending(self, kind: str, dedup_key: str) -> str | None:
        """找一个还没做完的同 key 任务 id。

        P1-2 之后它的角色变了：**不再当去重判据**（那有 check-then-act 竞态），
        而是"`INSERT` 撞唯一约束之后把已有 id 找回来"的手段。
        新数据直接查 `dedup_key` 列；老库里那一列可能是 NULL，
        所以**同时**保留对 payload 里 `_dedup_key` 的兼容查找。
        """
        with self._cursor() as conn:
            row = conn.execute(
                """SELECT id FROM jobs
                   WHERE kind = ? AND dedup_key = ? AND status IN (?, ?)
                   ORDER BY created_at ASC LIMIT 1""",
                (kind, dedup_key, PENDING, RUNNING),
            ).fetchone()
            if row:
                return str(row["id"])
            # 兼容：迁移之前入队的老任务，key 只存在 payload JSON 里
            rows = conn.execute(
                """SELECT id, payload FROM jobs
                   WHERE kind = ? AND status IN (?, ?) AND dedup_key IS NULL
                   ORDER BY created_at ASC""",
                (kind, PENDING, RUNNING),
            ).fetchall()
        for legacy in rows:
            try:
                payload = json.loads(legacy["payload"] or "{}")
            except json.JSONDecodeError:
                continue
            if payload.get("_dedup_key") == dedup_key:
                return str(legacy["id"])
        return None

    # ---------- 领取（乐观锁）
    def claim(self, owner: str, kinds: list[str] | None = None) -> dict | None:
        """领一个待办任务。没有就返回 None。

        ## 乐观锁在哪

        更新语句带 `AND status = 'pending'` —— 两个进程同时领同一个任务时，
        只有一个能把 status 从 pending 改成 running，**另一个更新 0 行、拿到 None**。
        这比"先查再改"安全（后者有竞态窗口）。

        ## 为什么领取时就写租约

        领取和写租约必须在**同一个 UPDATE** 里完成。分两步的话，
        中间崩溃会留下"running 但没有租约"的任务 —— 那种任务**永远不会被回收**。

        ## ★ 公平性：读者优先 + 写者老化（用户 2026-10-14 的要求）

        背景：这个队列同时服务两类活 ——
            **读者**（对话进程要检索，紧急、要快）
            **写者**（巩固/压缩任务，可以等，但**不能永远不等**）

        用户要求"**读者优先**"（他用的正是 408 里读者-写者问题的说法）。
        但纯读者优先会出**写者饥饿**：对话一直有，巩固任务永远排在后面。

        所以这里实现的是课本里的标准修法 —— **老化（aging）**：
            写者每等 `FAIRNESS_WRITER_AGING_SECONDS` 秒，优先级**等效提前若干秒**，
            超过 `FAIRNESS_WRITER_PRIORITY_AGE` 之后**直接插到读者前面**。

        **排队顺序**：`effective_age` 降序 —— 等得越久越先领。

        ⚠️ 为什么这里**不是**在 SQLite 上加读写锁：
        SQLite 的 WAL 模式**本身就是读者优先**（多读并发 + 单写独占，写不阻塞读），
        在它之上再手写一把读写锁只会更糟 —— 读者持锁会把写者推到 `busy_timeout` 超时，
        等于**把已经工作的机制搞坏**。所以公平性只做在**任务调度**这一层。
        """
        if not owner:
            raise ValueError("领取任务必须带 owner 标识（租约要知道是谁拿的）")

        lease_until = _iso(_now() + timedelta(seconds=self.lease_seconds))
        stamp = _iso()
        now_dt = _now()

        with self._cursor() as conn:
            sql = "SELECT id, kind, created_at FROM jobs WHERE status = ?"
            params: list[Any] = [PENDING]
            if kinds:
                placeholders = ", ".join("?" for _ in kinds)
                sql += f" AND kind IN ({placeholders})"
                params.extend(kinds)
            rows = conn.execute(sql, tuple(params)).fetchall()
            if not rows:
                return None

            chosen = self._pick_fairest(rows, now_dt)
            if chosen is None:
                return None

            # 乐观锁：带 status='pending' 条件，抢不到就是 0 行
            cur = conn.execute(
                """UPDATE jobs
                   SET status = ?, owner = ?, lease_until = ?, updated_at = ?,
                       attempts = attempts + 1
                   WHERE id = ? AND status = ?""",
                (RUNNING, owner, lease_until, stamp, chosen, PENDING),
            )
            if cur.rowcount == 0:
                return None
            claimed = conn.execute(
                "SELECT * FROM jobs WHERE id = ?", (chosen,)
            ).fetchone()
        return self._to_dict(claimed)

    def _pick_fairest(self, rows: list[sqlite3.Row], now_dt: datetime) -> str | None:
        """按 **读者优先 + 写者老化** 挑一个任务 id。

        规则（照 408 读者-写者问题的写法）：
            1. 写者等待超过 `FAIRNESS_WRITER_PRIORITY_AGE` → **插队**，按等最久的先来
            2. 否则 → 读者任务优先（对话要快）
            3. 同类之间 → 先到先得（等得久的先领）

        老化是**边等边涨**的：写者每多等一个 `FAIRNESS_WRITER_AGING_SECONDS`，
        就多算一个 `FAIRNESS_WRITER_AGING_SECONDS` 的等效年龄。
        这样"一直被读者插队"的写者终会因年龄涨上来而插到前面。
        """
        if not bool(config.FAIRNESS_READER_FIRST):
            # 关闭公平性策略 → 退回纯 FIFO（等最久的先领）
            return min(
                rows, key=lambda r: (r["created_at"] or "")
            )["id"]

        writer_kinds = set(config.FAIRNESS_WRITER_KINDS)
        age_per_aging = float(config.FAIRNESS_WRITER_AGING_SECONDS)
        priority_age = float(config.FAIRNESS_WRITER_PRIORITY_AGE)

        best_id: str | None = None
        best_key: tuple[int, float, str] = (0, 0.0, "")

        for row in rows:
            created = _parse(row["created_at"])
            if created is None:
                waited = 0.0
            else:
                waited = max(0.0, (now_dt - created).total_seconds())

            is_writer = str(row["kind"]) in writer_kinds
            if is_writer:
                # 写到一定程度就"等效年龄"暴涨，从而插到读者前面
                if waited >= priority_age:
                    tier = 2          # 最优先：等太久的写者
                    effective = waited
                else:
                    tier = 0          # 写者平时让读者
                    effective = waited * (
                        age_per_aging / priority_age if priority_age > 0 else 0.0
                    )
            else:
                tier = 1              # 读者优先
                effective = waited

            key = (tier, effective, str(row["created_at"] or ""))
            if best_id is None or key > best_key:
                best_key = key
                best_id = str(row["id"])
        return best_id

    def pending_by_kind(self, kinds: list[str] | None = None) -> dict[str, int]:
        """按任务类型统计待办数（看"写者有没有堆积"用这个）。"""
        sql = "SELECT kind, COUNT(*) AS n FROM jobs WHERE status = ?"
        params: list[Any] = [PENDING]
        if kinds:
            placeholders = ", ".join("?" for _ in kinds)
            sql += f" AND kind IN ({placeholders})"
            params.extend(kinds)
        sql += " GROUP BY kind"
        with self._cursor() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return {str(r["kind"]): int(r["n"]) for r in rows}

    def oldest_pending_age(self, kinds: list[str] | None = None) -> float:
        """最老的待办任务等了多久（秒）。返回 0 表示没有待办。

        这是**写者饥饿的度量**：如果这个数一直很大，说明写者被饿住了。
        """
        sql = "SELECT MIN(created_at) AS oldest FROM jobs WHERE status = ?"
        params: list[Any] = [PENDING]
        if kinds:
            placeholders = ", ".join("?" for _ in kinds)
            sql += f" AND kind IN ({placeholders})"
            params.extend(kinds)
        with self._cursor() as conn:
            row = conn.execute(sql, tuple(params)).fetchone()
        oldest = _parse(row["oldest"]) if row and row["oldest"] else None
        if oldest is None:
            return 0.0
        return max(0.0, (_now() - oldest).total_seconds())

    # ---------- 续租 / 完成 / 失败
    def renew(self, job_id: str, owner: str) -> bool:
        """续租。**长时间任务要在跑的过程中定期调它**，否则会被当成死进程回收。"""
        lease_until = _iso(_now() + timedelta(seconds=self.lease_seconds))
        with self._cursor() as conn:
            cur = conn.execute(
                """UPDATE jobs SET lease_until = ?, updated_at = ?
                   WHERE id = ? AND owner = ? AND status = ?""",
                (lease_until, _iso(), job_id, owner, RUNNING),
            )
            return cur.rowcount > 0

    def complete(self, job_id: str, owner: str) -> bool:
        """标记完成。**只在任务仍属于自己时才算数。**

        为什么带 `owner = ?`：租约过期后任务可能已被别的进程领走，
        这时原进程"完成"它是不合法的（会覆盖新进程的状态）。
        返回 False 表示"这个任务已经不是你的了"。
        """
        with self._cursor() as conn:
            cur = conn.execute(
                """UPDATE jobs SET status = ?, owner = NULL, lease_until = NULL,
                                    updated_at = ?, last_error = NULL
                   WHERE id = ? AND owner = ? AND status = ?""",
                (DONE, _iso(), job_id, owner, RUNNING),
            )
            return cur.rowcount > 0

    def fail(self, job_id: str, owner: str, error: str) -> str:
        """标记失败。

        返回这个任务**接下来会变成什么**：
            `"pending"` —— 还有重试次数，回到待办
            `"failed"`  —— 次数用尽，等人看
            `"lost"`    —— 任务已不属于自己（被回收了），什么都没改
        """
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT attempts, max_attempts FROM jobs WHERE id = ? AND owner = ? AND status = ?",
                (job_id, owner, RUNNING),
            ).fetchone()
            if row is None:
                return "lost"
            exhausted = int(row["attempts"]) >= int(row["max_attempts"])
            next_status = FAILED if exhausted else PENDING
            conn.execute(
                """UPDATE jobs SET status = ?, owner = NULL, lease_until = NULL,
                                   updated_at = ?, last_error = ?
                   WHERE id = ? AND owner = ?""",
                (next_status, _iso(), str(error)[:500], job_id, owner),
            )
            return next_status

    # ---------- 崩溃恢复：回收过期租约
    def recycle_expired(self) -> int:
        """把租约过期的 running 任务放回待办，返回回收了几条。

        **这就是 mark-and-sweep**（M1 的 `LogStore._protected_ids()` 用的同一模式）：
        按条件选候选 → 读回状态 → 逐条更新。**崩在任何一步都安全，重跑结果一样。**

        调用时机（两处都要）：
            1. 每个工作进程**启动时**（可能上次就是自己崩的）
            2. 运行中**定期**（别人的进程崩了）

        ## ⚠️ 这里修的是 P0-4 后半（外部审查抓出，我复核成立）

        旧实现**无条件**把过期的 running 放回 `PENDING`，**完全不看 `attempts`**。
        而 `fail()` 是看的（`attempts >= max_attempts` → `FAILED`）。后果：

            **已经耗尽重试次数的任务，租约一过期就"复活"** → 可以无限重试
            → `max_attempts` 这个机制等于白写。

        为什么这条是真缺陷：崩溃回收与失败重试**必须是同一套次数规则**。
        `max_attempts` 的用途正是"这个任务坏掉了，别无限转"，而**崩溃恰是最常见的失败形态**
        （租约机制存在的理由就是"进程死了"）—— 在最常见的失败路径上绕过上限，等于没有上限。

        修法：**先判次数，再决定去向** ——
            还有次数 → `PENDING`（回收，计入返回值）
            次数用尽 → `FAILED`（判死，不计数，等人看）
        """
        now = _iso()
        with self._cursor() as conn:
            # ① 次数用尽的：收进 failed（终态），不回收
            conn.execute(
                """UPDATE jobs SET status = ?, owner = NULL, lease_until = NULL,
                                   updated_at = ?,
                                   last_error = '租约过期且重试次数已用尽，收进 failed 等人看'
                   WHERE status = ? AND (lease_until IS NULL OR lease_until < ?)
                     AND attempts >= max_attempts""",
                (FAILED, now, RUNNING, now),
            )
            # ② 还有次数的：正常回收
            #
            # ⚠️ `last_error` **直接覆盖**而不是 `COALESCE(last_error, ...)`：
            #    旧代码用了 COALESCE，于是**上次的错误信息会永远占着这个字段**，
            #    "租约过期已被回收"永远写不进去 —— 排查时看到的是一条过时的旧错误。
            #    这条不是外部审查提的，是修 ① 时顺手看出来的。
            cur = conn.execute(
                """UPDATE jobs SET status = ?, owner = NULL, lease_until = NULL,
                                   updated_at = ?,
                                   last_error = '租约过期，已被回收'
                   WHERE status = ? AND (lease_until IS NULL OR lease_until < ?)""",
                (PENDING, now, RUNNING, now),
            )
            return cur.rowcount

    # ---------- 查询与统计
    def get(self, job_id: str) -> dict | None:
        with self._cursor() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._to_dict(row) if row else None

    def stats(self) -> dict[str, int]:
        """各状态的任务数（排查"为什么任务不跑"第一眼要看这个）。"""
        with self._cursor() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS n FROM jobs GROUP BY status"
            ).fetchall()
        out = {PENDING: 0, RUNNING: 0, DONE: 0, FAILED: 0}
        for row in rows:
            out[str(row["status"])] = int(row["n"])
        return out

    def list_jobs(self, status: str | None = None, limit: int = 20) -> list[dict]:
        sql = "SELECT * FROM jobs"
        params: list[Any] = []
        if status:
            sql += " WHERE status = ?"
            params.append(status)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(int(limit))
        with self._cursor() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [self._to_dict(r) for r in rows]

    def purge_done(self, keep_last: int = 0) -> int:
        """清掉已完成的任务，只留最后 N 条（避免无限增长）。"""
        with self._cursor() as conn:
            if keep_last <= 0:
                cur = conn.execute("DELETE FROM jobs WHERE status = ?", (DONE,))
            else:
                cur = conn.execute(
                    """DELETE FROM jobs WHERE status = ? AND id NOT IN (
                           SELECT id FROM jobs WHERE status = ?
                           ORDER BY updated_at DESC LIMIT ?)""",
                    (DONE, DONE, int(keep_last)),
                )
            return cur.rowcount

    @staticmethod
    def _to_dict(row: sqlite3.Row | None) -> dict:
        if row is None:
            return {}
        data = dict(row)
        try:
            data["payload"] = json.loads(data.get("payload") or "{}")
        except json.JSONDecodeError:
            data["payload"] = {}
        return data
