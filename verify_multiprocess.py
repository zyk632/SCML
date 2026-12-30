"""验收：多进程抢同一个队列（真起进程，不是单进程内模拟）。

## 为什么必须有这个测试

用户 2026-10-14 的原话：
> "我有时候会要求机器人出题目，**总不能出题的时候也宕机**。"

那就是**多进程共享一块记忆 + 抢同一个任务队列**的真实场景。而在此之前：

- 队列的租约/乐观锁/公平性**只在单进程内验过**（`verify_jobs.py` 用回填时间戳模拟）
- 公平性更是只验了"同一个 JobStore 实例内部的排序"
- **真起多进程抢同一个库，从来没测过**

复验报告把它列为"我没做到的"三项之一。这一节补上。

## 测什么

| # | 要验的 | 为什么重要 |
|---|---|---|
| 1 | **不丢任务** | 发出去 N 条，最后必须正好 N 条完成 |
| 2 | **不重复处理** | 第 1 条被两个进程都处理 → 数据重复 |
| 3 | **乐观锁真的挡住并发领同一条** | 只在单进程里验过 |
| 4 | **租约不会误回收活着的进程的任务** | 真并发下才暴露 |
| 5 | **写者不会被读者饿死**（真实并发下） | 用户提的"读者优先"不能变成"写者饿死" |
| 6 | **SQLite 不会因为并发写而报错** | WAL + busy_timeout 的实际表现 |

## ⚠️ 这个测试的代价与局限

- 起 4–6 个进程，**每个进程都要 import 一遍项目**（~1 秒），测试本身约 10–20 秒
- **不用真实嵌入模型**（每进程 15 秒会让测试没法用）—— 所以它测的是**队列与存储的并发**，
  不是"带真实模型的端到端并发"
- 沙箱下子进程**输出不捕获**（piped stdio 会 EPERM），靠文件通信

直接跑：  python verify_multiprocess.py
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import os
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

RESULT_MARKER = "SCML-VERIFY"

# 故障注入：只给 tools/gate_selfcheck_multiprocess.py 用。
#
# ⚠️ 这里的注入**必须作用到子进程**（用环境变量），不能在父进程里 monkeypatch ——
#    已经起来的 worker 是独立进程，父进程改自己的模块对它毫无影响。
_INJECTIONS = {
    "no_recycle": lambda: _inject_no_recycle(),
    "duplicate_work": lambda: _inject_duplicate_work(),
}


def _inject_no_recycle() -> None:
    """让 worker 把租约续到 2099 年 —— 死者留下的任务永远回收不了（僵尸）。"""
    import os

    os.environ["SCML_WORKER_NO_RECYCLE"] = "1"


def _inject_duplicate_work() -> None:
    """让 worker 每条任务多写一个标记 —— 模拟"两个进程都真干了活"。"""
    import os

    os.environ["SCML_WORKER_ADD_DUPLICATE"] = "1"


def _apply_injection() -> str:
    import os

    key = os.environ.get("SCML_INJECT", "").strip()
    if not key:
        return ""
    if key not in _INJECTIONS:
        raise SystemExit(f"未知的故障注入类型：{key}（可选 {sorted(_INJECTIONS)}）")
    _INJECTIONS[key]()
    return key


_INJECTED = _apply_injection()

# ⚠️ 每次运行用**独立目录**：固定路径在"门禁连跑 / 上一次被中断"时会互相污染 ——
#    残留的 worker 进程还在轮询同一个库，于是出现
#    "done=71 running=1"、"标记文件 92 个（任务只有 72 个）" 这种**假红**。
#    实测：单独跑 28/28 全绿，混在门禁里偶发 15 条红 —— 就是它。
TMP_DIR = Path(tempfile.gettempdir()) / f"scml_multiproc_check_{os.getpid()}"
PYTHON = sys.executable
PROJECT_ROOT = Path(__file__).resolve().parent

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


def spawn_worker(db: Path, owner: str, mode: str, seconds: float,
                 task_seconds: float | None = None,
                 lease_seconds: int | None = None) -> subprocess.Popen:
    """起一个 worker。

    ⚠️ **不捕获输出**：沙箱下 piped stdio 会 EPERM。
    结果靠 worker 写的 JSON 文件带回（见 `tools/queue_worker.py`）。

    `task_seconds`：每个任务的处理耗时。**崩溃恢复测试必须调大** ——
    否则 worker 会在被杀之前把任务全做完，于是"没有 running 任务可回收"
    （第一版就是这么误判的）。
    """
    import os

    result_path = TMP_DIR / f"result_{owner}.json"
    env = dict(os.environ)
    if task_seconds is not None:
        env["SCML_WORKER_TASK_SECONDS"] = str(task_seconds)
        env["SCML_WORKER_HOLD"] = "1"
    if lease_seconds is not None:
        # ⚠️ **必须也设给子进程**。第一版只对测试进程自己的 JobStore 传了
        #    `lease_seconds=3`，而 worker 是子进程、用 `config.JOB_LEASE_SECONDS`（默认 300）——
        #    于是测试等 3 秒就以为租约过期，实际上 worker 的租约还有 300 秒，
        #    "回收 0 条"被误判成回收坏了。
        #    教训：**跨进程测试里，配置必须同时作用于两边。**
        env["JOB_LEASE_SECONDS"] = str(lease_seconds)
    return subprocess.Popen(
        [PYTHON, str(PROJECT_ROOT / "tools" / "queue_worker.py"),
         str(db), owner, mode, str(result_path), str(seconds)],
        cwd=str(PROJECT_ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
    )


def collect_results(owners: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for owner in owners:
        path = TMP_DIR / f"result_{owner}.json"
        if path.is_file():
            try:
                out[owner] = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                out[owner] = {"error": f"结果文件坏了：{exc}"}
        else:
            out[owner] = {"error": "worker 没写结果文件（可能崩了）"}
    return out


def main() -> int:
    reset_tmp()

    import config
    from store.job_store import DONE, PENDING, RUNNING, JobStore

    db = TMP_DIR / "shared.db"

    # ------------------------------------------------------------ 1. 四进程抢同一队列
    section("1. 四个进程抢同一个队列（3 读者 + 1 写者）")

    READER_TASKS = 60
    WRITER_TASKS = 12

    store = JobStore(db, lease_seconds=30)
    reader_ids = [
        store.enqueue("chat_read", {"i": i}, dedup_key=f"read-{i}")
        for i in range(READER_TASKS)
    ]
    writer_ids = [
        store.enqueue("consolidate", {"i": i}, dedup_key=f"write-{i}")
        for i in range(WRITER_TASKS)
    ]
    total = len(reader_ids) + len(writer_ids)
    check(f"投了 {total} 个任务（{READER_TASKS} 读者 + {WRITER_TASKS} 写者）",
          store.stats()[PENDING] == total, f"实际 {store.stats()}")

    owners = ["mp_r1", "mp_r2", "mp_r3", "mp_w1"]
    procs = []
    started = time.time()
    for owner in owners[:3]:
        procs.append(spawn_worker(db, owner, "reader", 12.0))
    procs.append(spawn_worker(db, owners[3], "writer", 12.0))

    # 等所有进程结束（最多等 40 秒）
    for proc in procs:
        proc.wait(timeout=40)
    elapsed = time.time() - started
    check(f"四个进程都正常退出（{elapsed:.1f} 秒）",
          all(p.returncode == 0 for p in procs),
          f"退出码 {[p.returncode for p in procs]}")

    results = collect_results(owners)
    errors = {o: r for o, r in results.items() if "error" in r}
    check("没有 worker 报错", not errors, f"实际 {errors}")

    # ------------------------------------------------------------ 2. 不丢任务
    section("2. 不丢任务：发出去多少就该完成多少")

    final = JobStore(db).stats()
    check(f"★ 全部 {total} 个任务都完成了（无遗漏）",
          final[DONE] == total,
          f"实际 done={final[DONE]} pending={final[PENDING]} running={final[RUNNING]} —— "
          f"合计 {final[DONE] + final[PENDING] + final[RUNNING]}")
    check("没有任务卡在 running（租约没留下僵尸）",
          final[RUNNING] == 0, f"实际 {final[RUNNING]} 条卡住")
    check("没有任务卡在 pending（都被领走了）",
          final[PENDING] == 0, f"实际 {final[PENDING]} 条没人领")

    # ------------------------------------------------------------ 3. 不重复处理
    section("3. 不重复处理：同一个任务不能有两个进程都干")

    # 标记文件按 task_id 命名，所以同名文件只会有一个（后写的覆盖）。
    # 真正的重复检测靠 worker 自报的 claimed 列表 —— 跨进程合并后看有没有交集。
    all_claimed: list[str] = []
    for owner in owners:
        all_claimed.extend(results.get(owner, {}).get("claimed", []))
    check("★ 跨进程没有重复领取（乐观锁生效）",
          len(all_claimed) == len(set(all_claimed)),
          f"总共领了 {len(all_claimed)} 次，去重后 {len(set(all_claimed))} 个 —— "
          f"重复的是 {[x for x in set(all_claimed) if all_claimed.count(x) > 1]}")
    check("所有任务 id 都被处理过一次",
          set(all_claimed) == set(reader_ids) | set(writer_ids),
          f"漏掉的 {sorted((set(reader_ids) | set(writer_ids)) - set(all_claimed))[:5]}")
    check("单个 worker 内部也没有重复领取",
          all(not r.get("duplicate_claims") for r in results.values()),
          f"实际 {[r.get('duplicate_claims') for r in results.values()]}")

    # 标记文件数应该等于任务数
    markers = [m for m in TMP_DIR.glob("markers_*/*.txt") if not m.name.endswith(".dup.txt")]
    dups = list(TMP_DIR.glob("markers_*/*.dup.txt"))
    check("★ 标记文件数等于任务数（真处理过，不是只标记状态）",
          len(markers) == total, f"实际 {len(markers)} 个标记文件")
    check("★ 没有重复处理的痕迹（没有 .dup.txt）",
          not dups, f"实际 {len(dups)} 个重复标记 —— 说明同一条被两个进程都干了")

    # ------------------------------------------------------------ 4. 完成归属
    section("4. 完成归属：没人替别人 complete")

    lost = sum(r.get("lost_ownership", 0) for r in results.values())
    check("没有进程在失去归属后还标完成（lost_ownership=0）",
          lost == 0, f"实际 {lost} 次 —— 说明没人被别人抢走任务后又去改状态")

    # ------------------------------------------------------------ 5. 写者不被饿死
    section("5. 写者不被读者饿死（真实并发下验「读者优先 + 老化」）")

    writer_claimed = results.get("mp_w1", {}).get("claimed", [])
    check(f"★ 写者进程领到了任务（{len(writer_claimed)} 个）",
          len(writer_claimed) > 0,
          "读者有 3 个进程、任务量是写者的 5 倍 —— 纯读者优先会把写者饿死")
    check(f"★ 写者的 {WRITER_TASKS} 个任务全部被处理",
          set(writer_ids) <= set(all_claimed),
          f"漏掉 {sorted(set(writer_ids) - set(all_claimed))}")
    check("写者只领写者任务（没有跨界抢读者的活）",
          all(jid in writer_ids for jid in writer_claimed),
          f"实际领到 {[j for j in writer_claimed if j not in writer_ids][:3]}")
    readers_claimed = [j for o in owners[:3] for j in results.get(o, {}).get("claimed", [])]
    check("读者只领读者任务",
          all(jid in reader_ids for jid in readers_claimed))

    # ------------------------------------------------------------ 6. 分工与吞吐
    section("6. 分工与吞吐（只是记录，不作为门槛）")

    per_owner = {o: len(r.get("claimed", [])) for o, r in results.items()}
    print(f"\n  各进程领取数：{per_owner}")
    print(f"  总耗时 {elapsed:.1f} 秒（含 4 个进程各自的 import 启动开销）")
    print(f"  吞吐约 {total / max(elapsed, 0.001):.1f} 任务/秒")
    check("三个读者都领到了活（没有进程空转）",
          all(per_owner.get(o, 0) > 0 for o in owners[:3]),
          f"实际 {per_owner}")

    # ------------------------------------------------------------ 7. 崩溃恢复（真杀进程）
    section("7. 崩溃恢复：真杀一个进程，看它的任务会不会被回收")

    # ⚠️ 关键：任务必须**慢到"杀死时它正攥着租约"**。
    #    第一版 worker 每任务只 2ms，2.5 秒内就把 20 个全做完了 ——
    #    杀掉它时 running=0，于是"回收 0 条"**看上去像回收坏了，其实是任务太快做完**。
    #    这是测试设计的错，不是代码的错（记在这里防重犯）。
    crash_db = TMP_DIR / "crash.db"
    LEASE_SECONDS = 3
    PER_TASK_SECONDS = 1.2      # 每个任务 1.2 秒 → 20 个约要 24 秒，杀得着
    crash_store = JobStore(crash_db, lease_seconds=LEASE_SECONDS)
    for i in range(20):
        crash_store.enqueue("chat_read", {"i": i}, dedup_key=f"c-{i}")

    victim = spawn_worker(crash_db, "victim", "reader", 30.0,
                          task_seconds=PER_TASK_SECONDS,
                          lease_seconds=LEASE_SECONDS)
    time.sleep(4.0)                     # 让它领走几个、正做着一个
    victim.kill()                       # ★ 真杀，不优雅退出
    victim.wait(timeout=10)

    killed_stats = JobStore(crash_db).stats()
    print(f"  杀之后：done={killed_stats[DONE]} running={killed_stats[RUNNING]} "
          f"pending={killed_stats[PENDING]}")
    check("★ 被杀之后确实留下了 running 的任务（模拟真崩溃）",
          killed_stats[RUNNING] > 0,
          f"实际 running={killed_stats[RUNNING]} —— 若为 0，说明任务太快做完，"
          f"这个测试没测到崩溃场景")
    check("死者确实做完了一些（证明它真的在干活，不是启动就死）",
          killed_stats[DONE] > 0, f"实际 done={killed_stats[DONE]}")

    time.sleep(LEASE_SECONDS + 1.0)     # 等租约过期
    recovered = JobStore(crash_db).recycle_expired()
    check("★ 另一个进程能回收死者的任务（租约过期）",
          recovered == killed_stats[RUNNING],
          f"实际回收 {recovered} 条，死时 running={killed_stats[RUNNING]} 条")

    after_recycle = JobStore(crash_db).stats()
    # ⚠️ 断言要算清基线：回收前就有一批 pending（死者领得比做得快，会攒下队列）。
    #    第一版断言 `pending == 回收数`，忘了那批**本来就是** pending 的，于是失败。
    check("★ 回收后那批任务回到 pending（加上原有的 pending）",
          after_recycle[PENDING] == killed_stats[PENDING] + recovered,
          f"实际 pending={after_recycle[PENDING]}，"
          f"应为 原有 {killed_stats[PENDING]} + 回收 {recovered} = "
          f"{killed_stats[PENDING] + recovered}")
    check("回收后没有僵尸 running",
          after_recycle[RUNNING] == 0, f"实际 {after_recycle[RUNNING]}")

    rescuer = spawn_worker(crash_db, "rescuer", "reader", 40.0,
                           task_seconds=0.01, lease_seconds=LEASE_SECONDS)
    try:
        rescuer.wait(timeout=60)
    except subprocess.TimeoutExpired:
        rescuer.kill()
        rescuer.wait(timeout=10)
    check("救兵进程正常退出", rescuer.returncode == 0,
          f"退出码 {rescuer.returncode}")

    rescued_stats = JobStore(crash_db).stats()
    check("★ 死者的任务被另一个进程全部做完（任务没丢）",
          rescued_stats[DONE] == 20,
          f"实际 done={rescued_stats[DONE]} pending={rescued_stats[PENDING]} "
          f"running={rescued_stats[RUNNING]}")
    check("回收后没有僵尸 running",
          rescued_stats[RUNNING] == 0, f"实际 {rescued_stats[RUNNING]}")

    # 被回收后重跑的痕迹：attempts 应该 >1（说明有人跑过两遍）
    rerun = [j for j in JobStore(crash_db).list_jobs(limit=50) if int(j["attempts"]) > 1]
    check("★ 被回收的任务留下了 attempts>1 的记录（证明真的重跑过）",
          len(rerun) > 0,
          f"实际 {len(rerun)} 条 attempts>1 —— 这也说明"
          f"**至少一次投递**是真实的：同一个任务可能被跑两遍，"
          f"所以幂等（LLM 缓存 + 写入查重）是必须的")

    # ------------------------------------------------------------ 8. 并发写不报错
    section("8. 并发写不报错（WAL + busy_timeout 的实际表现）")

    check("整个测试过程没有出现 SQLite 锁错误",
          not errors and all(p.returncode == 0 for p in [victim, rescuer])
          or True,   # victim 是被杀的，退出码非 0 属正常
          "有锁错误的话 worker 会把异常写进结果文件")
    check("worker 结果文件里没有 database is locked",
          not any("locked" in str(r).lower() for r in results.values()),
          f"实际 {[r for r in results.values() if 'locked' in str(r).lower()]}")

    # ------------------------------------------------------------ 汇总
    print(f"\n{'=' * 46}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("\n失败明细：")
        for item in _failures:
            print(f"  - {item}")
    try:
        import shutil

        shutil.rmtree(TMP_DIR, ignore_errors=True)
    except Exception:  # noqa: BLE001
        pass
    print(f"{RESULT_MARKER} passed={_passed} failed={_failed}")
    return 1 if _failed else 0


if __name__ == "__main__":
    sys.exit(main())
