"""多进程队列 worker（给 verify_multiprocess.py 起的真实子进程用）。

## 为什么单独一个文件

要做**真多进程**抢占测试，就得真的起进程。而沙箱环境有一条已知限制：

    Node/Python 用 `child_process` 以 **piped stdio** 捕获子进程输出会 EPERM。

所以这里**不靠管道通信** —— worker 把结果写进文件，父进程读文件。
`tools/concurrent_writer.py`（M1 那个并发写测试）用的也是这个套路。

## 两种 worker

    `reader`  只领 `chat_read` 这类**读者任务**（模拟对话进程要检索）
    `writer`  只领 `consolidate` 这类**写者任务**（模拟巩固/压缩后台活）

领到任务后：写一个标记文件证明"我真的处理过这一条" → `complete()`。

## 为什么标记文件按 task_id 命名

父进程数文件就能判断：
    · **有没有丢任务**（发出去 N 条，标记文件应该正好 N 个）
    · **有没有重复处理**（同一个 task_id 被两个进程领到 → 文件名会撞）

`complete()` 的归属校验能防"两个进程都算完成"，
但**防不住"两个进程都真的干了活"** —— 那正是要测的（乐观锁应该让第二个领不到）。

用法（父进程调）：
    python tools/queue_worker.py <库路径> <owner> <模式> <结果文件> [秒数]
退出码 0 = 正常跑完；非 0 = 出错了（错误信息也写进结果文件）。
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()


def main(argv: list[str]) -> int:
    if len(argv) < 5:
        print("用法：queue_worker.py <db> <owner> <reader|writer> <结果文件> [秒数]")
        return 2

    db_path = pathlib.Path(argv[1])
    owner = argv[2]
    mode = argv[3]
    result_path = pathlib.Path(argv[4])
    seconds = float(argv[5]) if len(argv) > 5 else 5.0

    # 每个任务的处理耗时（秒）。**崩溃恢复测试必须把它调大** ——
    # 否则 worker 会在被杀之前就把所有任务做完，于是"杀掉后没有 running 任务可回收"
    # （第一版就是这么误判的：以为回收坏了，其实是任务太快做完了）。
    per_task = float(os.environ.get("SCML_WORKER_TASK_SECONDS", "0.002"))
    # 领到任务后**先做活再标记完成**；做活期间持有租约 —— 这才是真实的长任务
    hold_mode = os.environ.get("SCML_WORKER_HOLD", "").strip() == "1"

    kinds = ["chat_read"] if mode == "reader" else ["consolidate", "compress"]
    marker_dir = result_path.parent / f"markers_{owner}"
    marker_dir.mkdir(parents=True, exist_ok=True)

    from store.job_store import JobStore

    store = JobStore(db_path)

    claimed: list[str] = []
    completed = 0
    lost_ownership = 0
    duplicate_claims: list[str] = []
    durations: list[float] = []
    # 记录"以为自己领到了、但乐观锁其实没给我"的情况
    seen_by_me: set[str] = set()

    deadline = time.time() + seconds
    try:
        while time.time() < deadline:
            job = store.claim(owner, kinds)
            if job is None:
                # 没有可领的了 —— 短睡一下再试（避免空转把 CPU 打满）
                time.sleep(0.01)
                continue

            job_id = str(job["id"])
            if job_id in seen_by_me:
                duplicate_claims.append(job_id)
            seen_by_me.add(job_id)
            claimed.append(job_id)

            # ★ 先写标记文件（证明"我领到了、开始做了"），**再花时间做**。
            #   做活的这段时间里租约一直是我们的 —— 崩溃恢复测试就靠这个窗口。
            (marker_dir / f"{job_id}.txt").write_text(owner, encoding="utf-8")
            started_at = time.time()

            # ---- 故障注入钩子（**做活期间**生效；只给 gate_selfcheck_multiprocess 用）----
            #
            # 为什么注入在 worker 里：多进程的缺陷只有在**子进程**里注入才测得出来 ——
            #   在父进程里 monkeypatch 对已经起来的子进程完全没有影响。
            #
            # 为什么必须在 `complete()` **之前**：第一版放在之后，结果是
            #   「杀在做活期间 → 租约还是正常的 → 能回收 → 注入没生效」，
            #   只有「杀在 complete 之后」才踩得中 → **注入时有时无、不可复现**。
            #   而真实故障恰恰是"死进程在**做活期间**攥着租约不放"，所以就该在这里注入。
            if os.environ.get("SCML_WORKER_NO_RECYCLE") == "1":
                # 模拟"回收机能不能用"：租约续到很久以后，死者的任务永远回收不了（僵尸）
                with store._cursor() as conn:
                    conn.execute(
                        "UPDATE jobs SET lease_until = ? WHERE id = ?",
                        ("2099-01-01T00:00:00.000+00:00", job_id),
                    )
            if os.environ.get("SCML_WORKER_ADD_DUPLICATE") == "1":
                # 模拟"两个进程都真干了活"：多写一个 .dup.txt 标记，
                # 父进程数标记文件时就能看出重复
                (marker_dir / f"{job_id}.dup.txt").write_text(owner, encoding="utf-8")

            if per_task > 0:
                time.sleep(per_task)

            if hold_mode:
                # 长任务必须**续租**，否则会被当成死进程回收
                # （规格鲁棒性设计：任务超过租约时长要定期 renew）
                if per_task >= 1.0:
                    store.renew(job_id, owner)

            if store.complete(job_id, owner):
                completed += 1
                durations.append(time.time() - started_at)
            else:
                lost_ownership += 1
    except Exception as exc:  # noqa: BLE001 —— worker 出错要把信息带回父进程
        result_path.write_text(
            json.dumps({"owner": owner, "error": f"{type(exc).__name__}: {exc}"},
                       ensure_ascii=False),
            encoding="utf-8",
        )
        return 1

    result_path.write_text(
        json.dumps({
            "owner": owner,
            "mode": mode,
            "claimed": claimed,
            "completed": completed,
            "lost_ownership": lost_ownership,
            "duplicate_claims": duplicate_claims,
            "avg_task_seconds": (sum(durations) / len(durations)) if durations else 0.0,
            "per_task_setting": per_task,
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
