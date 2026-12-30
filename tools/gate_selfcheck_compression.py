"""门禁自检（对话内压缩）：证明 verify_compression.py 真的会红。

三个危险方向：
    compression_gap           有缺口仍用压缩页（模型看到缺段历史）
    compression_no_card       没 L2 卡也硬压（材料凭空消失）
    compression_not_in_prompt 压了但没进 prompt（只建表）

用法：  python tools/gate_selfcheck_compression.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("compression_gap", "★★ 有缺口仍用压缩页（缺段历史）"),
    ("compression_no_card", "★★ 没 L2 卡也硬压（材料凭空消失）"),
    ("compression_not_in_prompt", "★★ 压了但没进 prompt（只建表）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("对话内压缩", "verify_compression.py", CASES))
