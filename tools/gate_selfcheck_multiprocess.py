"""门禁自检（多进程）：证明「verify_multiprocess.py」真的会红。

多进程这一块最容易悄悄坏掉的是这两类（都**不抛异常**）：

    ① **回收机能不能用** → 进程崩了留下的任务永远卡在 running（僵尸），
       整个队列的容量被慢慢吃掉。这是"崩溃恢复"这个需求的**全部意义**所在。
    ② **乐观锁失效** → 同一个任务被两个进程都真干了活 → **数据重复**。

⚠️ 这两个注入都**作用到子进程**（靠环境变量 `SCML_WORKER_*`）。
在父进程里 monkeypatch 对已经起来的 worker 完全没有影响 ——
**这是多进程测试跟单进程测试的根本区别，也是它值得单独跑一遍的理由。**

代价：本测试会真起 5 个进程，约 40–60 秒。

用法：  python tools/gate_selfcheck_multiprocess.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("no_recycle", "回收机能不能用（崩掉的任务永远卡在 running）"),
    ("duplicate_work", "乐观锁失效（同一条被两个进程都干了）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("多进程队列", "verify_multiprocess.py", CASES))
