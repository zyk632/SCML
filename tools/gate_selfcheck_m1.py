"""门禁自检（M1 总验收）：证明「verify_m1.py」真的会红。

M1 验收验的是整机，所以注入打在**整机的那条链**上：
让 `main.py` 只跑第一句（turns 注入）—— 这正是真实抓到过的那个 bug
（`-m` 写成单值 store，重复传三次只有最后一句生效）。

用法：  python tools/gate_selfcheck_m1.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("turns", "CLI 只执行了部分轮次（-m 写成单值 store 的老 bug）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("M1 总验收", "verify_m1.py", CASES))
