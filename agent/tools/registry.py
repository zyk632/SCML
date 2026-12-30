"""工具注册表：**默认列表** + **按用户定制**（2026-10-28）。

## 两类来源

1. **内置工具**（代码里定义，本文件）：`web_search` / `web_fetch`；
2. **MCP 服务器**（外部进程，配置在后端库里的 `mcp_server` 表）
   —— 本轮先把"登记 + 默认停用 + 按用户开关"做出来，真正拉起进程调用是下一步。

## 覆盖规则（和用户画像同一个套路，别再发明第三套）

```
global（默认） → user（U003） → thread（只对某条话题线）
```

冲突按**特异性**取胜，不按更新时间；`enabled` 只有三种说法：

- 没有这一行 = **跟随上层**（继承）；
- `enabled=true/false` = 这一层显式打开/关掉；
- 用户可以把一个默认开启的工具关掉，也可以打开默认关闭的。

## 为什么工具要"默认列表"

模型能用的工具越多，越容易乱调（而且每次调用都花钱：搜索 ≈0.005 元/次）。
所以内置工具都带 `default_enabled`，默认只开真正需要的；
其余由用户按需在页面里打开 —— 这就是"私人定制"的实际含义。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable

from agent.tools import web


@dataclass
class ToolSpec:
    name: str
    label: str
    description: str
    parameters: dict[str, Any]
    run: Callable[..., dict]
    default_enabled: bool = False
    # 展示用：会不会花钱、危不危险、输出多大
    cost_note: str = ""
    danger: bool = False
    default_config: dict[str, Any] = field(default_factory=dict)

    def openai_tool(self) -> dict[str, Any]:
        """转成 OpenAI/DeepSeek 的 function calling 声明。"""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


BUILTIN_TOOLS: dict[str, ToolSpec] = {
    "web_search": ToolSpec(
        name="web_search",
        label="联网搜索",
        description=(
            "搜索实时网页。用户问的是**最近发生的事、新闻、别人的最新说法**，"
            "或者你确实不知道且需要外部信息时用它。返回标题、链接和摘要。"
            "不要用它查你的记忆或用户自己的事。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索词，1-128 字"},
                "count": {"type": "integer", "description": "返回条数 1-10，默认 5"},
            },
            "required": ["query"],
        },
        run=web.web_search,
        default_enabled=True,
        cost_note="每次成功搜索约 0.005 元（1000 次 5 元）",
    ),
    "web_fetch": ToolSpec(
        name="web_fetch",
        label="读取网页正文",
        description=(
            "抓取一个网页的正文（Markdown）。只有在搜索结果的摘要不够、"
            "或者用户直接给了链接时才用，正文会被截断。"
        ),
        parameters={
            "type": "object",
            "properties": {"url": {"type": "string", "description": "http(s) 链接"}},
            "required": ["url"],
        },
        run=web.web_fetch,
        default_enabled=True,
        cost_note="每次成功抓取约 0.005 元",
    ),
}


def _merge_layer(state: dict[str, dict], rows: list[dict]) -> None:
    """把一层的覆盖合进 `state`：显式 true/false 覆盖，缺行保持继承。"""
    for row in rows:
        name = str(row.get("tool") or "")
        if name not in state:
            continue
        state[name] = {
            **state[name],
            "enabled": bool(row.get("enabled")),
            "config": {**state[name].get("config", {}),
                       **(row.get("config") or {})},
            "scope": str(row.get("scope") or ""),
            "owner": str(row.get("owner") or ""),
        }


def effective_tools(user: str = "", thread_id: str = "") -> dict[str, dict[str, Any]]:
    """合并出"这个用户现在实际能用的工具"。

    `user` 传 `U003` 或完整 chat_id 都行（内部会归一成 `U003`）。
    """
    state: dict[str, dict[str, Any]] = {
        name: {
            "name": name,
            "label": spec.label,
            "description": spec.description,
            "enabled": bool(spec.default_enabled),
            "config": dict(spec.default_config),
            "scope": "",
            "owner": "",
        }
        for name, spec in BUILTIN_TOOLS.items()
    }
    try:
        from store.tool_store import ToolStore

        store = ToolStore()
        _merge_layer(state, store.list_rows(scope="global", owner=""))
        if user:
            from store.profile_store import user_owner

            _merge_layer(state, store.list_rows(scope="user", owner=user_owner(user)))
        if thread_id:
            _merge_layer(state, store.list_rows(scope="thread", owner=str(thread_id)))
    except Exception:  # noqa: BLE001 —— 配置读不出来时退回"内置默认"，绝不影响聊天
        return state
    return state


def openai_tools(user: str = "", thread_id: str = "") -> list[dict[str, Any]]:
    """给 LLM 的工具声明（只含启用的）。"""
    state = effective_tools(user, thread_id)
    return [
        BUILTIN_TOOLS[name].openai_tool()
        for name, item in state.items()
        if item.get("enabled") and name in BUILTIN_TOOLS
    ]


def execute_tool(name: str, arguments: dict[str, Any], *,
                 user: str = "", thread_id: str = "") -> dict[str, Any]:
    """执行一次工具调用。返回结构化结果；失败抛 `web.ToolError`。"""
    spec = BUILTIN_TOOLS.get(str(name))
    if spec is None:
        raise web.ToolError("unknown_tool", f"没有这个工具：{name}")
    state = effective_tools(user, thread_id)
    if not (state.get(name) or {}).get("enabled"):
        raise web.ToolError("disabled", f"工具 {name} 已被关闭（可在管理台打开）")
    config = dict((state.get(name) or {}).get("config") or {})
    args = {**(arguments or {})}
    # 默认配置只在调用方没给时补上（用户显式传的优先）
    for key, value in config.items():
        args.setdefault(key, value)
    try:
        return spec.run(**args)
    except TypeError as exc:
        raise web.ToolError("bad_arguments", f"工具参数不对：{exc}") from exc
