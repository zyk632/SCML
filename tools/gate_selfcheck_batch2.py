"""门禁自检（批次 2）：证明「verify_batch2.py」真的会红。

批次 2 最容易悄悄写错的是**公式系数**（抄错、半衰期当 λ、gamma 忘了）——
这几种错都不抛异常，只会让排序慢慢不对，光看结果很难发现。所以注入的都是系数。

用法：  python tools/gate_selfcheck_batch2.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("w1", "相关度权重被改（0.5 → 0.9）"),
    ("w2", "近因权重被清零（新记录不再占优）"),
    ("w3", "重要性权重被清零（高分记忆不再占优）"),
    ("gamma", "gamma 忘了放大（1.0 而不是 2）"),
    ("lambda_vs_halflife", "把半衰期当 λ 直接用（经典写错法）"),
    ("llm_weight", "双通道权重被改成单通道（0.6/0.4 → 1.0/0.0）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("批次 2", "verify_batch2.py", CASES))
