"""门禁自检（LLM Key 管理）：证明「verify_keys.py」真的会红。

危险方向：
    key_switch_ignored    页面切了 Key，后端还用 .env（假功能）
    key_masks_plaintext   接口把明文 Key 回显给前端

用法：  python tools/gate_selfcheck_keys.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("key_switch_ignored", "★★ 切了不生效（页面能切、后端没接上）"),
    ("key_masks_plaintext", "★★ 明文回显（接口返回完整 Key）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("LLM Key 管理", "verify_keys.py", CASES))
