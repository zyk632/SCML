"""门禁自检（常驻偏好）：证明 verify_standing_rules.py 真的会红。

危险方向：
    rules_not_injected   常驻偏好没进 system prompt
    stale_rule_kept      更新规则时旧 active 没失效
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("rules_not_injected", "★★ 常驻偏好没进 prompt"),
    ("forecast_becomes_rule", "★★ 「以后的打算」被当成指令（每轮都当偏好注入）"),
]


def _run() -> int:
    return run_batch_selfcheck("常驻偏好", "verify_standing_rules.py", CASES)


if __name__ == "__main__":
    sys.exit(_run())
