"""任务队列 + LLM 缓存验收（压缩/巩固/窗口提取三者共用的底座）。

对应用户 2026-10-14 的两件要求：
    "任务突然中断了该怎么办，总不能从头执行"（见 `任务恢复调研.md`）
    "把这个活分配给另一个进程……通过共享存储也好、进程通信也罢"（见 `对话内压缩设计.md`）

要验的四件事（对应 `鲁棒性设计.md` 第三节的"三层保障"）：
    ① **持久化 + 租约** → 进程崩了任务不丢（过期自动回收）
    ② **乐观锁领取**     → 两个进程抢同一任务只有一个成功
    ③ **幂等写入**       → 任务被跑两遍时不产生重复（靠 LLM 缓存 + 归属校验）
    ④ 崩溃恢复真的能续   → 杀进程后任务被回收并重跑

⚠️ 本文件验的是**队列与缓存的机制**，不是"压缩做得好不好"（那是 M2）。

直接跑：  python verify_jobs.py
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

RESULT_MARKER = "SCML-VERIFY"

# 故障注入：只给 tools/gate_selfcheck_jobs.py 用（CODING_STANDARDS §六.6）。
# 注入的都是"队列/缓存最核心的保证"，坏掉时**不会抛异常、只会悄悄失效**：
# 乐观锁、租约精度、缓存指纹、完成归属校验。
_INJECTIONS = {
    "no_optimistic_lock": lambda: _inject_no_optimistic_lock(),
    "second_precision_lease": lambda: _inject_second_precision(),
    "cache_fingerprint_ignores_input": lambda: _inject_cache_ignore_input(),
    "no_ownership_check": lambda: _inject_no_ownership_check(),
    "fifo_no_fairness": lambda: _inject_fifo_no_fairness(),
    "writer_holds_lock": lambda: _inject_writer_holds_lock(),
    # ★ P0-4：回收绕过 max_attempts
    "recycle_ignores_max_attempts": lambda: _inject_recycle_ignores_max_attempts(),
    # ★ P1-2：去重退回"先查后插"（check-then-act 竞态）
    "dedup_check_then_act": lambda: _inject_dedup_check_then_act(),
}


def _inject_dedup_check_then_act() -> None:
    """复现 P1-2：去重退回**应用层先查后插**（去掉数据库的唯一索引保证）。

    外部审查提出、我复核成立。做法有两点，缺一不可：
      ① **删掉那条部分唯一索引** —— 它才是本次修复的实质（把去重交给数据库）；
      ② 让 `enqueue` 退回"先查后插"，并把 `dedup_key` 塞回 payload
         （因为列的写入还在，不模拟旧写法则幂等仍会生效，测不出竞态）。

    注入后 `verify_jobs.py` 第 5b 节的并发断言应当变红。
    """
    from store import job_store as js

    def patched(self, kind, payload=None, *, max_attempts=3, dedup_key=None):
        # ① 把唯一索引删掉 —— 数据库层不再拦重复
        with self._cursor() as conn:
            conn.execute("DROP INDEX IF EXISTS idx_job_dedup_unique")
        if dedup_key:
            # ② 退回应用层"先查后插"
            existing = self.find_pending(kind, dedup_key)
            if existing:
                return existing
        job_id = str(js.uuid.uuid4())
        stamp = js._iso()
        payload_json = js.json.dumps(payload or {}, ensure_ascii=False)
        if dedup_key:
            payload_json = js.json.dumps(
                {**(payload or {}), "_dedup_key": dedup_key}, ensure_ascii=False)
        with self._cursor() as conn:
            conn.execute(
                """INSERT INTO jobs (id, kind, payload, status, attempts, max_attempts,
                                     created_at, updated_at, dedup_key)
                   VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?)""",
                (job_id, kind, payload_json, js.PENDING, int(max_attempts),
                 stamp, stamp, dedup_key),
            )
        return job_id

    js.JobStore.enqueue = patched


def _inject_recycle_ignores_max_attempts() -> None:
    """复现 P0-4 后半：租约回收**无条件**把过期任务放回 pending，不看 `attempts`。

    外部审查抓出、我复核成立。注入方式是把 `recycle_expired` 换回旧行为 ——
    如果第 4b 节的断言是假绿，这个注入就抓不住。
    """
    from store import job_store as js

    def patched(self):
        now = js._iso()
        with self._cursor() as conn:
            cur = conn.execute(
                """UPDATE jobs SET status = ?, owner = NULL, lease_until = NULL,
                                   updated_at = ?,
                                   last_error = '租约过期，已被回收'
                   WHERE status = ? AND (lease_until IS NULL OR lease_until < ?)""",
                (js.PENDING, now, js.RUNNING, now),
            )
            return cur.rowcount

    js.JobStore.recycle_expired = patched


def _inject_fifo_no_fairness() -> None:
    """忽略公平性策略，退回纯 FIFO —— 读者优先与写者老化全部失效。"""
    from store import job_store as js

    def patched(self, rows, now_dt):
        return min(rows, key=lambda r: (r["created_at"] or ""))["id"]

    js.JobStore._pick_fairest = patched


def _inject_writer_holds_lock() -> None:
    """⚠️ 在 SQLite 之上再手写一把"全局串行锁" —— **这是错误做法**，注入它是为了证明门禁会抓。

    为什么错：SQLite 的 WAL 本身就是读者优先（多读并发 + 单写独占，写不阻塞读）。
    在上面再压一把串行锁，会让**每次访问都排队**，
    写者被读者洪流推到 `busy_timeout` 超时 —— 等于把已经工作的机制搞坏。
    """
    from store import job_store as js

    original_claim = js.JobStore.claim

    def patched(self, owner, kinds=None):
        # 模拟"全局锁"：把所有并发访问串行化，且写作期间读者一律失败
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT id FROM jobs WHERE status = ? ORDER BY created_at ASC LIMIT 1",
                (js.PENDING,),
            ).fetchone()
            if row is None:
                return None
            # 故意模拟"锁被读者占着，写者领不到"：把 consolidate 一律挡掉
            job = conn.execute("SELECT * FROM jobs WHERE id = ?", (row["id"],)).fetchone()
            if job is not None and str(job["kind"]) in ("consolidate", "compress", "extract"):
                return None
            conn.execute(
                "UPDATE jobs SET status = ?, owner = ? WHERE id = ?",
                (js.RUNNING, owner, row["id"]),
            )
        record = self.get(row["id"])
        return record or None

    js.JobStore.claim = patched


def _inject_no_optimistic_lock() -> None:
    """领取时不带 `status='pending'` 条件 —— 两个进程能抢到同一个任务。"""
    import sqlite3

    import memory  # noqa: F401  确保包已加载
    from store import job_store as js

    original = js.JobStore.claim

    def patched(self, owner, kinds=None):
        # 直接把第一个 pending 改成 running，不带条件（有竞态窗口）
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT id FROM jobs WHERE status = ? ORDER BY created_at ASC LIMIT 1",
                (js.PENDING,),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE jobs SET status = ?, owner = ? WHERE id = ?",
                (js.RUNNING, owner, row["id"]),
            )
            claimed = conn.execute("SELECT * FROM jobs WHERE id = ?", (row["id"],)).fetchone()
        return self._to_dict(claimed)

    js.JobStore.claim = patched


def _inject_second_precision() -> None:
    """时间戳退回秒级 —— 租约实际上要晚最多 1 秒才生效。"""
    from store import job_store as js

    def patched(moment=None):
        return (moment or js._now()).isoformat(timespec="seconds")

    js._iso = patched


def _inject_cache_ignore_input() -> None:
    """缓存指纹只用调用类型，不含提示词内容 —— 换输入也会误命中。"""
    from store import llm_cache as lc

    def patched(kind: str, prompt: str, model: str = "", **extra) -> str:
        import hashlib

        return hashlib.sha256(kind.encode("utf-8")).hexdigest()  # ← 只看 kind

    lc.fingerprint = patched


def _inject_no_ownership_check() -> None:
    """complete 时不校验归属 —— 租约过期后原进程还能覆盖新进程的状态。"""
    from store import job_store as js

    def patched(self, job_id: str, owner: str) -> bool:
        with self._cursor() as conn:
            cur = conn.execute(
                """UPDATE jobs SET status = ?, owner = NULL, lease_until = NULL
                   WHERE id = ? AND status = ?""",   # ← 去掉了 owner = ?
                (js.DONE, job_id, js.RUNNING),
            )
            return cur.rowcount > 0

    js.JobStore.complete = patched


def _apply_injection() -> str:
    import os

    key = os.environ.get("SCML_INJECT", "").strip()
    if not key:
        return ""
    if key not in _INJECTIONS:
        raise SystemExit(f"未知的故障注入类型：{key}（可选 {sorted(_INJECTIONS)}）")
    _INJECTIONS[key]()
    return key


# 必须在模块导入时生效（后续 from-import 会把对象绑走）
_INJECTED = _apply_injection()
if _INJECTED:
    print(f"（故障注入已生效：{_INJECTED} —— 本次理应报错）")

# ★ 每个进程用**独立临时目录**（2026-10-19 修）：
#   原来固定用 `%TEMP%/scml_jobs_check`。如果上一次门禁没跑完、进程还活着，
#   两个 verify_jobs 会抢同一个目录（rmtree / SQLite 文件锁），表现为**整批卡死**。
#   实测：重叠运行时第二次会一直等文件锁；单独跑只要 6 秒。
#   测试必须能并行/重入，所以目录名带随机后缀。
TMP_DIR = Path(tempfile.mkdtemp(prefix="scml_jobs_check_"))

import atexit  # noqa: E402  —— 只在测试脚本里用，放这里避免影响导入顺序

atexit.register(lambda: shutil.rmtree(TMP_DIR, ignore_errors=True))

_passed = 0
_failed = 0
_failures: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    global _passed, _failed
    if condition:
        _passed += 1
        print(f"  [OK]   {label}")
    else:
        _failed += 1
        _failures.append(f"{label} {detail}".strip())
        print(f"  [FAIL] {label} {detail}".rstrip())


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def reset_tmp() -> None:
    import time

    if not TMP_DIR.exists():
        TMP_DIR.mkdir(parents=True)
        return
    # ⚠️ 删不掉就**直接报错**，不许静默继续。
    #
    # 旧写法（本仓库有 10 个 verify_*.py 是这么写的）重试 5 次后什么都不做，
    # 然后 `mkdir(parents=True)` —— 于是测试会在**上一次留下的残留库**上跑。
    # 实测后果（2026-10-15）：`verify_jobs.py` 间歇性报
    # 「租约过期后回收了 1 条 实际 0」—— 那不是代码错，是残留库让计数不对，
    # 而且只偶尔出现，极难定位。
    #
    # 按项目准则「不许静默失败」：环境没弄干净就必须说出来。
    # （`verify_batch1.py` 从一开始就是正确写法，注释里写明过这个理由 ——
    #   这 10 个文件是退化的副本，现在对齐回去。）
    last_error: Exception | None = None
    for _ in range(5):
        try:
            shutil.rmtree(TMP_DIR)
            TMP_DIR.mkdir(parents=True)
            return
        except PermissionError as exc:
            last_error = exc
            time.sleep(0.3)
    raise RuntimeError(
        f'测试临时目录删不掉：{TMP_DIR}' + chr(10)
        + f'  最后一次错误：{last_error}' + chr(10)
        + '  —— 多半是还有未关闭的 SQLite 连接（Windows 会锁库）。' + chr(10)
        + '  —— 绝不能静默继续：测试会在残留库上跑，给出假红或假绿。'
    )


def main() -> int:
    reset_tmp()

    import config
    from store.job_store import DONE, FAILED, PENDING, RUNNING, JobStore
    from store.llm_cache import LLMCache, fingerprint

    db = TMP_DIR / "jobs.db"

    # ------------------------------------------------------------ 1. 队列基础
    section("1. 队列基础：入队 / 领取 / 完成")

    q = JobStore(db, lease_seconds=60)
    job_id = q.enqueue("compress", {"session_id": "s-1"})
    check("入队返回任务 id", isinstance(job_id, str) and len(job_id) == 36)
    check("新任务是 pending", q.get(job_id)["status"] == PENDING)
    check("attempts 从 0 开始", q.get(job_id)["attempts"] == 0)
    check("payload 能原样取回", q.get(job_id)["payload"]["session_id"] == "s-1")

    claimed = q.claim("worker-1", ["compress"])
    check("能领到任务", claimed is not None and claimed["id"] == job_id)
    check("领取后状态是 running", q.get(job_id)["status"] == RUNNING)
    check("领取者被记下（租约要知道是谁拿的）", q.get(job_id)["owner"] == "worker-1")
    check("领取时 attempts 加一", q.get(job_id)["attempts"] == 1)
    check("领取时写了租约（否则崩溃后永远回收不了）",
          q.get(job_id)["lease_until"] is not None)

    check("领过之后队列空了", q.claim("worker-1", ["compress"]) is None)
    check("complete 成功（任务还属于自己）", q.complete(job_id, "worker-1"))
    check("完成后状态是 done", q.get(job_id)["status"] == DONE)
    check("完成后清掉 owner 与租约",
          q.get(job_id)["owner"] is None and q.get(job_id)["lease_until"] is None)

    check("空 owner 领取会报错（租约必须知道是谁）",
          _raises(lambda: q.claim("")))
    check("空任务类型入队会报错", _raises(lambda: q.enqueue("")))
    check("领不存在的类型返回 None", q.claim("worker-1", ["不存在的类型"]) is None)

    # ------------------------------------------------------------ 2. 乐观锁
    section("2. 乐观锁：两个进程抢同一个任务只有一个成功")

    q2 = JobStore(TMP_DIR / "lock.db", lease_seconds=60)
    q2.enqueue("consolidate", {"n": 1})
    a = q2.claim("worker-A", ["consolidate"])
    b = q2.claim("worker-B", ["consolidate"])
    check("A 抢到了", a is not None)
    check("B 抢不到（乐观锁生效）", b is None,
          "做法：UPDATE 带 status='pending' 条件，第二个进程更新 0 行")
    check("任务归属是 A", q2.get(a["id"])["owner"] == "worker-A")
    check("B 的抢失败没有把 attempts 弄脏",
          q2.get(a["id"])["attempts"] == 1)

    # 归属校验：不是自己的就不能完成
    check("B 不能完成 A 的任务（归属校验）", not q2.complete(a["id"], "worker-B"))
    check("任务状态没被 B 改坏", q2.get(a["id"])["status"] == RUNNING)

    # ------------------------------------------------------------ 3. 崩溃回收
    section("3. 崩溃回收：租约过期 → 任务自动回到待办")

    q3 = JobStore(TMP_DIR / "recycle.db", lease_seconds=1)   # 1 秒租约，方便测
    jid = q3.enqueue("compress", {"session_id": "s-dead"})
    q3.claim("worker-doomed", ["compress"])
    check("任务处于 running", q3.get(jid)["status"] == RUNNING)

    check("租约没过期时不会回收（不误抢活着的进程的任务）",
          q3.recycle_expired() == 0)

    import time

    time.sleep(1.2)
    recycled = q3.recycle_expired()
    check("租约过期后回收了 1 条", recycled == 1, f"实际 {recycled}")
    check("回收后状态回到 pending", q3.get(jid)["status"] == PENDING)
    check("回收后清掉 owner（可以被别人领）", q3.get(jid)["owner"] is None)
    check("回收时记下原因（不静默）",
          "回收" in (q3.get(jid)["last_error"] or ""),
          f"实际 {q3.get(jid)['last_error']!r}")

    reclaimed = q3.claim("worker-new", ["compress"])
    check("另一个进程能重新领到它（任务没丢）",
          reclaimed is not None and reclaimed["id"] == jid)
    check("重领后 attempts 是 2（记录了被跑过两次）",
          q3.get(jid)["attempts"] == 2)

    check("回收是幂等的（再调一次没有可回收的）", q3.recycle_expired() == 0)

    # ------------------------------------------------------------ 4. 续租与超次
    section("4. 续租与重试次数")

    q4 = JobStore(TMP_DIR / "renew.db", lease_seconds=60)
    jid4 = q4.enqueue("long-task", {}, max_attempts=2)
    q4.claim("w", ["long-task"])
    check("续租成功（长任务靠它避免被误回收）", q4.renew(jid4, "w"))
    check("非归属者不能续租", not q4.renew(jid4, "别人"))

    check("失败一次后回到 pending（还有重试次数）",
          q4.fail(jid4, "w", "第一次失败") == PENDING)
    check("失败原因被记下", "第一次失败" in (q4.get(jid4)["last_error"] or ""))

    q4.claim("w", ["long-task"])
    check("第二次失败后变成 failed（次数用尽）",
          q4.fail(jid4, "w", "第二次失败") == FAILED)
    check("failed 的任务不会再被领取", q4.claim("w", ["long-task"]) is None)

    check("失败者不是归属者时返回 lost（不覆盖新归属）",
          q4.fail(jid4, "别人", "x") == "lost")

    # ------------------------------------------------------------ 4b. P0-4
    section("4b. ★ P0-4：租约回收**不许绕过** max_attempts")

    # 这一节是**反例测试**，验的是外部审查抓出的 P0-4 后半（我复核成立）：
    #
    #     `recycle_expired()` 无条件把租约过期的 running 任务放回 `PENDING`，
    #     **完全不看 `attempts`**。而 `fail()` 是看的（`attempts >= max_attempts` → FAILED）。
    #
    # 后果：**已经耗尽重试次数的任务，租约一过期就"复活"** → 可以无限重试。
    #     这直接推翻了 `max_attempts` 这个机制本身的存在意义。
    #
    # 为什么这条重要：崩溃回收（recycle）和失败重试（fail）必须是**同一套次数规则**，
    #     否则"上限"只在一条路径上有效 —— 而崩溃恰恰是最常见的失败形态。
    import time as _t

    # (a) 还有次数 → 应当正常回收
    q4b = JobStore(TMP_DIR / "recycle_attempts.db", lease_seconds=1)
    j_ok = q4b.enqueue("compress", {"n": "还有次数"}, max_attempts=3)
    q4b.claim("w1", ["compress"])                       # attempts → 1
    _t.sleep(1.2)
    r_ok = q4b.recycle_expired()
    check("（对照）还有次数的任务正常回收", r_ok == 1 and q4b.get(j_ok)["status"] == PENDING,
          f"recycled={r_ok} status={q4b.get(j_ok)['status']}")

    # (b) 次数已用尽 → 不该回收
    q4c = JobStore(TMP_DIR / "recycle_exhausted.db", lease_seconds=1)
    j_ex = q4c.enqueue("compress", {"n": "次数用尽"}, max_attempts=1)
    q4c.claim("w1", ["compress"])                       # attempts=1 == max_attempts=1
    rec_before = q4c.get(j_ex)
    check("前置：这次认领已经把 attempts 用满",
          rec_before["attempts"] == rec_before["max_attempts"] == 1,
          f"attempts={rec_before['attempts']} max={rec_before['max_attempts']}")

    _t.sleep(1.2)
    r_ex = q4c.recycle_expired()
    rec_after = q4c.get(j_ex)
    check("★★ 次数用尽的任务**不回到 pending**（否则 max_attempts 形同虚设）",
          rec_after["status"] != PENDING,
          f"实际 status={rec_after['status']} —— "
          "租约过期就复活 = 可以无限重试，max_attempts 白写")
    check("★★ 次数用尽的过期任务应收进 failed（等人看，而不是继续转）",
          rec_after["status"] == FAILED,
          f"实际 {rec_after['status']}")
    check("★ 它不再能被领取（failed 是终态）",
          q4c.claim("w2", ["compress"]) is None,
          "能领到就说明它又回到轮转里了")
    check("提交原因（不静默失败）",
          "次数" in (rec_after["last_error"] or "")
          or "用尽" in (rec_after["last_error"] or "")
          or "租约" in (rec_after["last_error"] or ""),
          f"实际 {rec_after['last_error']!r}")
    check("（回收与 fail 走同一套次数规则）",
          r_ex == 0,
          f"实际回收了 {r_ex} 条 —— 次数用尽的不该被'回收'，只该被'判失败'")

    # ------------------------------------------------------------ 5. 入队去重
    section("5. 入队去重（周期性扫描不会堆出重复任务）")

    q5 = JobStore(TMP_DIR / "dedup.db")
    a1 = q5.enqueue("compress", {"session_id": "s-x"}, dedup_key="s-x")
    a2 = q5.enqueue("compress", {"session_id": "s-x"}, dedup_key="s-x")
    check("同 dedup_key 不会重复入队", a1 == a2, f"{a1} vs {a2}")
    check("队列里只有 1 条", q5.stats()[PENDING] == 1)

    a3 = q5.enqueue("compress", {"session_id": "s-y"}, dedup_key="s-y")
    check("不同 dedup_key 会各自入队", a3 != a1)
    check("队列里现在 2 条", q5.stats()[PENDING] == 2)

    q5.claim("w", ["compress"])
    q5.complete(a1, "w")
    a4 = q5.enqueue("compress", {"session_id": "s-x"}, dedup_key="s-x")
    check("已完成的同 key 任务可以再次入队（下次还会需要压）", a4 != a1)

    # ------------------------------------------------------------ 5b. P1-2
    section("5b. ★ P1-2：并发入队不许堆出重复任务（check-then-act 竞态）")

    # 这一节验的是外部审查提出的 P1-2（我复核成立）：
    # 旧 `enqueue` 是**先查后插**：
    #
    #     existing = self.find_pending(kind, dedup_key)   # ← 两个进程都能查到"没有"
    #     if existing: return existing
    #     INSERT ...                                       # ← 于是两个都插进去
    #
    # 两个进程同时入队同一个 key 时**都能通过检查** → 堆出两个做同一件事的任务。
    # 而"周期性扫描 + 多进程 worker"正是本项目要支持的场景（verify_multiprocess.py），
    # 所以这不是理论问题。
    #
    # 修法：把去重交给**数据库的部分唯一索引**，让 INSERT 自己去撞。
    # 下面用**真线程并发**验证 —— 不是"顺序调两次"（那测不出竞态）。
    import threading

    q5b = JobStore(TMP_DIR / "dedup_race.db")
    N = 20
    ids: list[str] = []
    errors: list[str] = []
    lock = threading.Lock()
    barrier = threading.Barrier(N)      # 让 N 个线程尽可能同时冲进去

    def _race_enqueue() -> None:
        try:
            barrier.wait(timeout=10)
            got = q5b.enqueue("compress", {"session_id": "race"}, dedup_key="race")
            with lock:
                ids.append(got)
        except Exception as exc:        # noqa: BLE001
            with lock:
                errors.append(f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=_race_enqueue) for _ in range(N)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    check("并发入队没有线程出错（撞唯一约束要被正确接住，不是抛给调用方）",
          not errors, f"实际错误 {errors[:3]}")
    check(f"★★ 队列里只有 1 条（{N} 个线程抢同一个 key）",
          q5b.stats()[PENDING] == 1,
          f"实际 {q5b.stats()[PENDING]} 条 —— check-then-act 竞态会堆出多个")
    check("★★ 所有线程拿到的都是同一个 id（幂等入队）",
          len(set(ids)) == 1, f"实际 {len(set(ids))} 个不同 id：{sorted(set(ids))[:4]}")
    check("线程数都对（没有线程被静默丢掉）", len(ids) == N, f"实际 {len(ids)}/{N}")

    # 部分唯一索引的语义边界：**已完成**的 key 要能再次入队
    q5b.claim("w", ["compress"])
    q5b.complete(ids[0], "w")
    again = q5b.enqueue("compress", {"session_id": "race"}, dedup_key="race")
    check("★ 部分唯一索引：已完成的 key **可以**再次入队（不是全表唯一）",
          again != ids[0], f"实际 {again} vs {ids[0]}")
    check("再次入队后队列里确实有 1 条 pending",
          q5b.stats()[PENDING] == 1)

    # ------------------------------------------------------------ 6. LLM 缓存
    section("6. LLM 缓存：崩溃重跑不重复计费")

    cache = LLMCache(TMP_DIR / "cache.db")
    calls = {"n": 0}

    def expensive() -> str:
        calls["n"] += 1
        return "摘要结果"

    r1, hit1 = cache.cached_call("summarize", "把这段话摘要一下", expensive)
    check("首次调用未命中缓存", hit1 is False)
    check("首次调用真的执行了", calls["n"] == 1)
    check("拿到了结果", r1 == "摘要结果")

    r2, hit2 = cache.cached_call("summarize", "把这段话摘要一下", expensive)
    check("第二次命中缓存", hit2 is True)
    check("★ 命中缓存时**没有真的调用**（这就是省钱的地方）", calls["n"] == 1,
          f"实际调了 {calls['n']} 次")
    check("命中时返回同样的结果", r2 == r1)

    r3, hit3 = cache.cached_call("summarize", "换一段完全不同的输入", expensive)
    check("换输入就不命中（指纹含提示词全文）", hit3 is False and calls["n"] == 2)

    _, hit4 = cache.cached_call("summarize", "把这段话摘要一下", expensive, model="别的模型")
    check("换模型也不命中", hit4 is False and calls["n"] == 3)

    _, hit5 = cache.cached_call("另一类任务", "把这段话摘要一下", expensive)
    check("换调用类型也不命中", hit5 is False and calls["n"] == 4)

    stats = cache.stats()
    # ⚠️ 第一版断言 hits >= 2，错了：本次只有**一次**命中
    #    （"换模型"那条是未命中，不是命中）。断言要按实际调用序列算清楚。
    check("统计里记了命中次数", stats["hits"] == 1, f"实际 {stats}")
    check("统计里记了本次真调次数", stats["calls_this_run"] == 4)
    check("命中与未命中分别计数（能算出省了多少次）",
          stats["hits_this_run"] == 1 and stats["calls_this_run"] == 4)

    # 指纹的确定性
    check("同一输入指纹稳定（跨进程可复现）",
          fingerprint("k", "p", "m") == fingerprint("k", "p", "m"))
    check("不同输入指纹不同", fingerprint("k", "p") != fingerprint("k", "q"))

    # 关掉缓存就不起作用
    off = LLMCache(TMP_DIR / "cache.db", enabled=False)
    calls_off = {"n": 0}

    def count_off() -> str:
        calls_off["n"] += 1
        return "x"

    off.cached_call("k", "p", count_off)
    off.cached_call("k", "p", count_off)
    check("关掉缓存后每次都真调（排查缓存污染时用）", calls_off["n"] == 2)

    # 清缓存
    check("purge 能清空", cache.purge() >= 1)
    check("清空后 entries 为 0", cache.stats()["entries"] == 0)

    # ------------------------------------------------------------ 7. 幂等的完整演示
    section("7. 完整演示：任务被跑两遍时，第二次不再花钱")

    # 模拟"慢但活着的进程 + 回收后重跑"这个真实场景
    q7 = JobStore(TMP_DIR / "demo.db", lease_seconds=1)
    cache7 = LLMCache(TMP_DIR / "demo.db")
    paid_calls = {"n": 0}

    def do_work(payload: dict) -> str:
        """任务体：里面有一次昂贵的 LLM 调用（走缓存）。"""
        def call() -> str:
            paid_calls["n"] += 1
            return f"为 {payload['session_id']} 生成的摘要"

        text, hit = cache7.cached_call(
            "summarize", f"摘要 {payload['session_id']}", call,
        )
        return text

    jid7 = q7.enqueue("compress", {"session_id": "s-real"})

    # 第一次执行
    job = q7.claim("worker-1", ["compress"])
    out1 = do_work(job["payload"])
    check("第一次执行花了一次钱", paid_calls["n"] == 1)

    # 模拟：worker-1 卡住，租约过期，任务被回收，worker-2 重跑
    time.sleep(1.3)
    recycled7 = q7.recycle_expired()
    check("过期任务被回收（为下一段演示准备）", recycled7 == 1, f"实际回收 {recycled7} 条")
    job2 = q7.claim("worker-2", ["compress"])
    check("worker-2 领到了被回收的任务", job2 is not None)
    out2 = do_work(job2["payload"])

    check("★ 第二次重跑**没有再花钱**（命中缓存）", paid_calls["n"] == 1,
          f"实际花了 {paid_calls['n']} 次 —— 缓存没生效的话会重复计费")
    check("两次产出完全一致（幂等）", out1 == out2)
    check("worker-1 此时已不能完成它（归属校验）", not q7.complete(job["id"], "worker-1"))
    check("worker-2 能完成它", q7.complete(job2["id"], "worker-2"))

    # ------------------------------------------------------------ 8. 共享访问公平性
    section("8. 读者优先 + 写者老化（408 读者-写者问题）")

    # 用户 2026-10-14："记忆系统解离出来当共享资源，同时读者优先"
    #
    # ⚠️ 这里测的是**任务调度层的公平性**，不是 SQLite 的锁。
    #    SQLite 的 WAL 本身已是读者优先；在它上面再加读写锁会把写者推到 busy_timeout 超时。
    #
    # 手法：**回填 created_at** 来模拟"已经等了多久"。
    # 比 sleep 好 —— 确定性、不拖慢门禁、能把"等 90 秒"这种场景瞬间造出来。

    def backdate(queue, job_id: str, seconds: float) -> None:
        from datetime import datetime, timedelta, timezone

        stamp = (datetime.now(timezone.utc).astimezone()
                 - timedelta(seconds=seconds)).isoformat(timespec="milliseconds")
        with queue._cursor() as conn:
            conn.execute("UPDATE jobs SET created_at = ? WHERE id = ?", (stamp, job_id))

    fair = JobStore(TMP_DIR / "fair.db")

    # 8a. 读者优先：读者后到，也先被领
    writer_job = fair.enqueue("consolidate", {"n": 1})
    reader_job = fair.enqueue("chat_read", {"q": "x"})
    backdate(fair, writer_job, 5)      # 写者等了 5 秒（未到插队阈值）
    first = fair.claim("w", ["consolidate", "chat_read"])
    check("★ 读者优先：年轻的写者排在读者后面",
          first is not None and first["id"] == reader_job,
          f"领到的是 {first['kind'] if first else None}，期望 chat_read")

    # 8b. 写者老化：等够久就插到读者前面
    fair2 = JobStore(TMP_DIR / "fair2.db")
    w_old = fair2.enqueue("compress", {"n": 1})
    r_new = fair2.enqueue("chat_read", {"q": "y"})
    backdate(fair2, w_old, config.FAIRNESS_WRITER_PRIORITY_AGE + 30)  # 等太久了
    first2 = fair2.claim("w", ["compress", "chat_read"])
    check(f"★ 写者等超过 {config.FAIRNESS_WRITER_PRIORITY_AGE} 秒后**插到读者前面**",
          first2 is not None and first2["id"] == w_old,
          f"领到的是 {first2['kind'] if first2 else None}，期望 compress")
    check("插队后读者还在（没被丢掉）", fair2.claim("w", ["chat_read"]) is not None)

    # 8c. 同类之间先到先得
    fair3 = JobStore(TMP_DIR / "fair3.db")
    a = fair3.enqueue("chat_read", {"i": 1})
    b = fair3.enqueue("chat_read", {"i": 2})
    backdate(fair3, a, 3)
    check("同类任务先到先得（等久的先领）",
          fair3.claim("w", ["chat_read"])["id"] == a)

    # 8d. 关闭公平性策略 → 退回纯 FIFO
    original_fair = config.FAIRNESS_READER_FIRST
    config.FAIRNESS_READER_FIRST = False
    try:
        fair4 = JobStore(TMP_DIR / "fair4.db")
        w4 = fair4.enqueue("consolidate", {})
        r4 = fair4.enqueue("chat_read", {})
        backdate(fair4, w4, 10)
        check("关掉公平性后按 FIFO（等最久的先领，不看读写身份）",
              fair4.claim("w", ["consolidate", "chat_read"])["id"] == w4)
    finally:
        config.FAIRNESS_READER_FIRST = original_fair

    # 8e. 老化是渐进的，不是"要么 0 要么满"
    fair5 = JobStore(TMP_DIR / "fair5.db")
    w_mid = fair5.enqueue("compress", {})
    backdate(fair5, w_mid, config.FAIRNESS_WRITER_PRIORITY_AGE - 5)
    r5 = fair5.enqueue("chat_read", {})
    check("未到阈值的写者仍然让读者（老化还没顶上来）",
          fair5.claim("w", ["compress", "chat_read"])["id"] == r5)

    # 8f. 饥饿度量
    fair6 = JobStore(TMP_DIR / "fair6.db")
    check("没有待办时最老等待为 0", fair6.oldest_pending_age() == 0.0)
    starved = fair6.enqueue("consolidate", {})
    backdate(fair6, starved, 120)
    age = fair6.oldest_pending_age(["consolidate"])
    check("能测出写者等了多久（饥饿度量）", 119 <= age <= 130,
          f"实际 {age:.1f} 秒")
    check("按类型统计待办数",
          fair6.pending_by_kind(["consolidate"]) == {"consolidate": 1})

    # 8g. 不可知的任务类型不会崩（FAIRNESS_WRITER_KINDS 之外的一律当读者）
    fair7 = JobStore(TMP_DIR / "fair7.db")
    unknown = fair7.enqueue("没登记过的类型", {})
    check("未登记的 kind 当作读者处理（不崩）",
          fair7.claim("w", ["没登记过的类型"])["id"] == unknown)

    # ------------------------------------------------------------ 9. 维护
    section("9. 维护：统计与清理")

    q8 = JobStore(TMP_DIR / "maint.db")
    ids = [q8.enqueue("t", {"i": i}) for i in range(5)]
    for i, jid in enumerate(ids[:3]):
        q8.claim("w", ["t"])
        q8.complete(jid, "w")
    stats8 = q8.stats()
    check("统计各状态数量正确",
          stats8[DONE] == 3 and stats8[PENDING] == 2, f"实际 {stats8}")
    check("purge_done 清掉已完成", q8.purge_done() == 3)
    check("purge 后待办还在", q8.stats()[PENDING] == 2)
    check("list_jobs 能按状态查", len(q8.list_jobs(status=PENDING)) == 2)

    # ------------------------------------------------------------ 汇总
    print(f"\n{'=' * 46}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("\n失败明细：")
        for item in _failures:
            print(f"  - {item}")
    print(f"{RESULT_MARKER} passed={_passed} failed={_failed}")
    return 1 if _failed else 0


def _raises(fn) -> bool:
    try:
        fn()
    except Exception:
        return True
    return False


if __name__ == "__main__":
    sys.exit(main())
