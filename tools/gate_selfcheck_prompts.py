"""门禁自检（提示词页）：证明「verify_prompts_api.py」真的会红。

危险方向：
    rule_scope_ignored  "只给这个用户加"实际写到全局（影响所有人）
    rule_hard_delete    "停用"变成物理删除（内置规则删了又回来）

用法：  python tools/gate_selfcheck_prompts.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("rule_scope_ignored", "★★ 作用范围被忽略（只给某人加 → 影响所有人）"),
    ("rule_hard_delete", "★★ 停用变物理删除（删了又回来）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("提示词页", "verify_prompts_api.py", CASES))
