"""子智能体（后台任务执行者）。

- `run.py`：内置定义 + 运行器 + 第一个只读子智能体 `memory_auditor`
- 设计见 `docs/设计/子智能体与提示词优化_2026-10-31.md`
"""

from __future__ import annotations

from agent.subagents.prompt_critic import prompt_critic_scan
from agent.subagents.run import (
    BUILTIN,
    audit_memory,
    ensure_seeded,
    run_agent,
    seed_builtin,
)

__all__ = [
    "BUILTIN", "audit_memory", "ensure_seeded", "prompt_critic_scan",
    "run_agent", "seed_builtin",
]
