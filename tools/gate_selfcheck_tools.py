"""门禁自检（工具与 MCP）：证明「verify_tools.py」真的会红。

危险方向：
    tools_ignore_overrides  按用户开关不生效（"私人定制"是摆设）
    tool_budget_off         调用循环没有上限（模型一直搜，一直花钱）

用法：  python tools/gate_selfcheck_tools.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("tools_ignore_overrides", "★★ 按用户开关不生效（私人定制是摆设）"),
    ("tool_budget_off", "★★ 工具循环没上限（模型一直搜、一直花钱）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("工具与 MCP", "verify_tools.py", CASES))
