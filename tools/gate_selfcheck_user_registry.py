"""门禁自检（用户登记 / 按用户覆盖）：证明「verify_user_registry.py」会红。

危险方向：
    extra_prompt_dropped       页面里写的补充要求被丢掉 → 改了白改
    persona_override_ignored   按用户覆盖的人格被忽略 → 所有人的说话方式都一样

用法：  python tools/gate_selfcheck_user_registry.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("extra_prompt_dropped", "★★ 补充要求没进 prompt（页面里写了不生效）"),
    ("persona_override_ignored", "★★ 按用户覆盖的人格被忽略（所有人一个样）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("用户登记/按用户覆盖", "verify_user_registry.py", CASES))
