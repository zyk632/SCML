"""门禁自检（任务队列 + LLM 缓存）：证明「verify_jobs.py」真的会红。

队列/缓存最容易悄悄坏掉的是这几类（都**不抛异常、只让保证静默失效**）：
    ① 领取不带乐观锁条件 → 两个进程抢到同一个任务，白干两遍
    ② 时间戳秒级精度   → 租约要晚最多 1 秒才生效（回收不及时）
    ③ 缓存指纹不含输入 → 换输入也误命中，拿到**错的**结果
    ④ complete 不校验归属 → 租约过期后原进程能覆盖新进程的状态
    ⑤ **回收绕过 max_attempts**（P0-4）→ 次数用尽的任务租约一过期就"复活"，
       可以无限重试，`max_attempts` 等于白写

这五条里 ③ 最危险：它不是"慢一点"，是**静默给出错误结果**。
⑤ 次之：它在**最常见的失败形态**（进程崩了）上绕过上限。

用法：  python tools/gate_selfcheck_jobs.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("no_optimistic_lock", "领取不带乐观锁（两个进程抢到同一任务）"),
    ("second_precision_lease", "时间戳秒级精度（租约生效不及时）"),
    ("cache_fingerprint_ignores_input", "缓存指纹不含输入（误命中给出错结果）"),
    ("no_ownership_check", "complete 不校验归属（能覆盖新进程状态）"),
    ("fifo_no_fairness", "退回纯 FIFO（读者优先与写者老化全失效）"),
    ("writer_holds_lock", "在 SQLite 上再压一把锁（写者被推到超时，错误做法）"),
    ("recycle_ignores_max_attempts", "★ P0-4：回收绕过 max_attempts（次数用尽还能无限重试）"),
    ("dedup_check_then_act", "★ P1-2：去重退回先查后插（并发入队堆出重复任务）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("任务队列与缓存", "verify_jobs.py", CASES))
