"""模型可调用的工具（内置 + 按用户定制）。

- `web.py`      DeepSeek 官方搜索 / 抓取接口
- `registry.py` 默认列表、按用户覆盖、执行入口
"""

from __future__ import annotations

from agent.tools.registry import (
    BUILTIN_TOOLS,
    ToolSpec,
    effective_tools,
    execute_tool,
    openai_tools,
)

__all__ = [
    "BUILTIN_TOOLS", "ToolSpec", "effective_tools", "execute_tool", "openai_tools",
]
