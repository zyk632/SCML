"""门禁自检（用户画像）：证明「verify_profile.py」真的会红。

危险方向：
    profile_ignore_specificity  继承顺序乱来（全局压掉个人设置）
    profile_no_budget           画像无上限塞进 prompt（挤掉检索记忆）

用法：  python tools/gate_selfcheck_profile.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("profile_ignore_specificity", "★★ 继承不按特异性（全局压掉个人设置）"),
    ("profile_no_budget", "★★ 画像不设预算（挤掉检索记忆）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("用户画像", "verify_profile.py", CASES))
