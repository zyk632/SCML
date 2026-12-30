"""门禁自检（派生历史信任边界）：证明 verify_prompt_trust.py 真的会红。

危险方向：
    derived_as_system   压缩页/时间线又变回 system 消息

用法：  python tools/gate_selfcheck_prompt_trust.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("derived_as_system", "★★ 派生历史又变回 system 优先级"),
]


def _run() -> int:
    return run_batch_selfcheck("派生历史信任边界", "verify_prompt_trust.py", CASES)


if __name__ == "__main__":
    sys.exit(_run())
