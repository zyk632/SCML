"""门禁自检（主动消息）：证明「verify_proactive.py」真的会红。

危险方向：
    busy_ignored  "我在忙"不生效（照样半小时后再来找）
    quiet_sends   静默时段失效（半夜发消息）

用法：  python tools/gate_selfcheck_proactive.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("busy_ignored", "★★ 用户说在忙，偏移没放大"),
    ("quiet_sends", "★★ 静默时段仍然发消息"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("主动消息", "verify_proactive.py", CASES))
