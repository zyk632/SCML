"""门禁自检（单会话停服）：证明「verify_mute.py」真的会红。

封禁这件事写错，后果都很直接：
    mute_ignored    停服判断失效 → 说了停还照样回（运营上更难看）
    mute_all_chats  停服判断永远 True → 一个用户的问题把所有人停了

用法：  python tools/gate_selfcheck_mute.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("mute_ignored", "★★ 停服判断失效（说了停还照样回）"),
    ("mute_all_chats", "★★ 停服判断永远 True（一个人把所有人停了）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("单会话停服", "verify_mute.py", CASES))
