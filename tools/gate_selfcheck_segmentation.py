"""门禁自检（话题分段）：证明「verify_segmentation.py」真的会红。

分段最容易悄悄坏掉的是这四类（都**不抛异常**）：
    ① 关掉时间兜底 —— 隔了一夜的两句话被并成一段
    ② 关掉段长上限 —— 单段可以无限长（摘要卡塞不下）
    ③ 判据 1/2 的"或"改回"且" —— **阈值调大时反而漏掉真边界**（这就是第一版的真 bug）
    ④ 判据整体失效（永远只返回一段）

③ 最有价值：它是**实测抓出来的**（阈值扫描发现 0.99 时漏了一个落差 0.986 的边界），
不是靠读代码看出来的。注入它就是保证这个 bug 不会回来。

用法：  python tools/gate_selfcheck_segmentation.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("no_idle_gap", "关掉时间兜底（隔一夜的并成一段）"),
    ("no_max_size", "关掉段长上限（单段无限长）"),
    ("delta_threshold_as_and", "判据 1/2 的「或」改回「且」（阈值大时漏边界）"),
    ("never_segment", "判据整体失效（永远一段）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("话题分段", "verify_segmentation.py", CASES))
