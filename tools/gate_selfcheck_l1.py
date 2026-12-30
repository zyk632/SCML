"""门禁自检（L1 现象层）：证明 verify_l1.py 真的会红。

三个危险方向：
    no_l1_write           L1 根本没写（只是报告里说写了）
    l1_not_in_prompt      L1 写了但 L2 提取时没用（多一张表而已）
    l1_in_normal_search   L1 统计混进常规检索（把统计当经验卡）

用法：  python tools/gate_selfcheck_l1.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("no_l1_write", "★★ L1 根本没落库（只写报告）"),
    ("l1_not_in_prompt", "★★ L1 写了但没进 L2 提示词（多一张表而已）"),
    ("l1_in_normal_search", "★★ L1 统计混进常规检索（把统计当经验卡）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("L1 现象层", "verify_l1.py", CASES))
