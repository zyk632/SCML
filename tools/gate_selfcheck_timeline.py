"""门禁自检（跨会话时间线）：证明 verify_timeline.py 真的会红。

三个危险方向：
    timeline_no_refresh     事件根本没建（只建表）
    timeline_not_in_prompt  建了但没进 prompt
    timeline_reversed       顺序反了（“上次”变成“最早”）

用法：  python tools/gate_selfcheck_timeline.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("timeline_no_refresh", "★★ 时间线事件根本没建（只建表）"),
    ("timeline_not_in_prompt", "★★ 时间线没进 prompt（只建表）"),
    ("timeline_reversed", "★★ 时间线顺序反了（“上次”变“最早”）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("跨会话时间线", "verify_timeline.py", CASES))
