"""门禁自检（子智能体）：证明「verify_agents.py」真的会红。

危险方向：
    agent_ignores_enabled  停用了还在跑（用户以为关了，其实一直在花 token）
    auditor_writes         体检顺手改库（只读变只写）

用法：  python tools/gate_selfcheck_agents.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("agent_ignores_enabled", "★★ 停用了还在跑（enabled 不生效）"),
    ("auditor_writes", "★★ 体检顺手改库（只读变只写）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("子智能体", "verify_agents.py", CASES))
