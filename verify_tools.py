"""工具（默认列表 + 按用户定制 + 调用循环）验收（2026-10-28）。

## 这一批防什么

1. **"默认列表"只是个摆设**：页面能开关，但真正生效的还是代码里写死的；
2. **按用户定制没接上**：给 A 关掉搜索，B 也跟着没了；
3. **循环没有上限**：模型一直要调工具 → 一直花钱（每次搜索 ≈0.005 元）；
4. **工具失败拖垮回答**：搜索超时/没余额，整轮直接报错；
5. **工具结果被当成指令**：外部网页内容必须只当数据（提示词里有硬规则）。

## 跑法

    python verify_tools.py
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

_passed = 0
_failed = 0
_failures: list[str] = []

RESULT_MARKER = "SCML-VERIFY"

_INJECTIONS = {
    "tools_ignore_overrides": lambda: _inject_ignore_overrides(),
    "tool_budget_off": lambda: _inject_budget_off(),
}


def _inject_ignore_overrides() -> None:
    """按用户覆盖不生效（永远用内置默认）。"""
    from agent.tools import registry

    original = registry.effective_tools

    def patched(user="", thread_id=""):
        state = original(user, thread_id)
        for name, item in state.items():
            item["enabled"] = bool(registry.BUILTIN_TOOLS[name].default_enabled)
            item["scope"] = ""
        return state

    registry.effective_tools = patched


def _inject_budget_off() -> None:
    """循环不设上限（模型一直要调就一直调）。

    ⚠️ 必须打在**调用时**：`main()` 开头会显式把上限设成默认值，
    在导入期改 config 会被它覆盖掉（第一次自检就踩了，没抓住）。
    """
    from agent import graph

    original = graph.Nodes._run_tool_loop

    def patched(self, messages, response, tool_log, state):
        import config as cfg

        cfg.TOOL_MAX_ROUNDS = 99
        cfg.TOOL_MAX_CALLS_PER_TURN = 99
        return original(self, messages, response, tool_log, state)

    graph.Nodes._run_tool_loop = patched


def check(name: str, ok: bool, detail: str = "") -> None:
    global _passed, _failed
    if ok:
        _passed += 1
        print(f"  [OK]   {name}")
    else:
        _failed += 1
        _failures.append(name)
        print(f"  [FAIL] {name}  {detail}")


def section(title: str) -> None:
    print(f"\n=== {title} ===")


class _Resp:
    def __init__(self, content: str = "", tool_calls=None, reasoning: bool = False):
        self.content = content
        self.tool_calls = list(tool_calls or [])
        self.backend = "fake"
        self.prompt_tokens = 10
        self.completion_tokens = 5
        self.total_tokens = 15
        self.cache_hit_tokens = 0
        self.cache_miss_tokens = 0
        self.cache_hit_rate = 0.0
        self.reasoning_content = ""
        self.truncated_by_reasoning = reasoning
        self.finish_reason = "stop" if not tool_calls else "tool_calls"
        self.raw = {}


class _ScriptedLlm:
    """按脚本返回：先要调工具，再给最终回答。"""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def chat(self, messages, *, temperature=None, max_tokens=None, tools=None):
        self.calls.append({"messages": [dict(item) for item in messages],
                           "tools": tools})
        if self.script:
            return self.script.pop(0)
        return _Resp("（脚本用完了）")


def main() -> int:
    import config

    tmp = Path(tempfile.mkdtemp(prefix="scml_tools_"))
    config.DATA_DIR = tmp / "data"
    (tmp / "data").mkdir(parents=True, exist_ok=True)
    config.TOOL_CALLING_ENABLED = True
    config.TOOL_MAX_ROUNDS = 2
    config.TOOL_MAX_CALLS_PER_TURN = 3

    from agent.tools import BUILTIN_TOOLS, effective_tools, execute_tool, openai_tools
    from agent.tools import web as web_mod
    from store.tool_store import ToolStore

    # ------------------------------------------------------------ 1
    section("1. ★★ 默认列表")
    check("★★ 内置工具里有两个", set(BUILTIN_TOOLS) == {"web_search", "web_fetch"},
          str(sorted(BUILTIN_TOOLS)))
    specs = openai_tools("")
    check("★★ 转成 function calling 声明", len(specs) == 2
          and specs[0]["type"] == "function"
          and specs[0]["function"]["name"] in BUILTIN_TOOLS,
          str(specs)[:120])
    check("★ 默认是开启的（内置默认）",
          effective_tools("")["web_search"]["enabled"] is True)

    # ------------------------------------------------------------ 2
    section("2. ★★ 按用户定制：关掉只影响这个人")
    store = ToolStore()
    store.set(scope="user", owner="U001", tool="web_search", enabled=False)
    check("★★ 给 U001 关掉搜索 → U001 没有搜索",
          effective_tools("U001")["web_search"]["enabled"] is False,
          str(effective_tools("U001")["web_search"]))
    check("★★ 别人不受影响（U002 仍然有）",
          effective_tools("U002")["web_search"]["enabled"] is True)
    check("★★ 生效来源标成 user",
          effective_tools("U001")["web_search"]["scope"] == "user",
          str(effective_tools("U001")["web_search"]))
    check("★★ 关掉之后真的调不动（不是只改了个标志位）",
          _raises(lambda: execute_tool("web_search", {"query": "x"}, user="U001"),
                  code="disabled"))

    store.set(scope="global", owner="", tool="web_fetch", enabled=False)
    check("★★ 全局关掉 → 所有人都没有",
          effective_tools("U002")["web_fetch"]["enabled"] is False)
    check("★★ 用户层可以反过来打开（特异性高于全局）",
          _user_opens_fetch(store, effective_tools))

    store.set(scope="thread", owner="t-1", tool="web_search", enabled=True)
    check("★★ 话题线层覆盖用户层",
          effective_tools("U001", "t-1")["web_search"]["enabled"] is True,
          str(effective_tools("U001", "t-1")["web_search"]))
    store.remove(scope="user", owner="U001", tool="web_search")
    check("★★ 删掉覆盖 → 回到继承（内置默认）",
          effective_tools("U001")["web_search"]["enabled"] is True)

    # ------------------------------------------------------------ 3
    section("3. ★★ 搜索/抓取的客户端（用假 HTTP，不真的花钱）")
    store.set(scope="global", owner="", tool="web_fetch", enabled=True)
    calls = []

    def fake_post(path, payload, *, timeout):
        calls.append((path, payload))
        if path.endswith("/search"):
            return {"results": [
                {"title": "某公司招股书", "url": "https://example.com/a",
                 "summary": "某公司科技提交了招股书。" * 3, "rerank_score": 2.4,
                 "site_name": "Example"},
                {"title": "第二条", "url": "https://example.com/b",
                 "summary": "x", "rerank_score": 1.2},
            ]}
        return {"title": "文章", "content": "正文" * 3000}

    original_post = web_mod._post
    web_mod._post = fake_post
    try:
        result = execute_tool("web_search", {"query": "某公司", "count": 2})
        check("★★ 搜索返回精简结果（标题/链接/摘要）",
              result["count"] == 2 and result["results"][0]["title"] == "某公司招股书",
              str(result)[:120])
        check("★ 摘要被截断（不把 800 字全塞回模型）",
              len(result["results"][0]["summary"]) <= 700,
              str(len(result["results"][0]["summary"])))
        check("★★ 请求打到官方 Search 接口",
              calls and calls[0][0] == "/v1/tools/search", str(calls[:1]))
        fetched = execute_tool("web_fetch", {"url": "https://example.com/a"})
        check("★★ 抓取正文被截断并标记",
              fetched["truncated"] is True and len(fetched["content"]) <= 4000,
              str(len(fetched["content"])))
    finally:
        web_mod._post = original_post

    def http_error(status):
        raise web_mod.ToolError(
            {402: "no_balance", 429: "rate_limited"}.get(status, "http_error"),
            "假的", status=status,
        )

    web_mod._post = lambda path, payload, *, timeout: http_error(402)
    try:
        check("★★ 余额不足 → 明确的错误码（不是笼统的失败）",
              _raises(lambda: execute_tool("web_search", {"query": "x"}),
                      code="no_balance"))
    finally:
        web_mod._post = original_post

    # ------------------------------------------------------------ 4
    section("4. ★★ 调用循环：模型要搜就搜，搜完再答")
    from agent.graph import Nodes

    tool_call = {"id": "call_1", "name": "web_search",
                 "arguments": {"query": "某公司 招股书"}}
    llm = _ScriptedLlm([_Resp("", [tool_call]), _Resp("我查到了：某公司提交了招股书。")])
    nodes = Nodes(memory_stream=None, retriever=None, llm_client=llm)

    web_mod._post = fake_post
    try:
        out = nodes.respond({
            "session_id": "s1", "user_text": "某公司那边有信儿了吗",
            "messages": [], "retrieved": [], "metrics": {},
            "persona": "", "extra_prompt": "", "profile_section": "",
            "tools_user": "", "thread_id": "",
        })
    finally:
        web_mod._post = original_post
    check("★★ 调了两次模型（先搜、再答）", len(llm.calls) == 2, str(len(llm.calls)))
    check("★★ 最终回复来自第二次", "招股书" in out["reply"], out["reply"][:40])
    check("★★ 第二次请求里带回了工具结果（role=tool）",
          any(item.get("role") == "tool" for item in llm.calls[1]["messages"]),
          str([item.get("role") for item in llm.calls[1]["messages"]])[-80:])
    check("★★ 工具调用被记进 metrics（页面/追踪要用）",
          len(out["metrics"].get("tool_calls") or []) == 1,
          str(out["metrics"].get("tool_calls")))
    check("★★ 第一次请求带了 tools 声明", bool(llm.calls[0]["tools"]))

    # ------------------------------------------------------------ 5
    section("5. ★★ 预算：模型一直要调也必须有上限")
    always = [_Resp("", [tool_call]) for _ in range(20)]
    llm2 = _ScriptedLlm(always + [_Resp("结束了")])
    nodes2 = Nodes(memory_stream=None, retriever=None, llm_client=llm2)
    web_mod._post = fake_post
    try:
        out2 = nodes2.respond({
            "session_id": "s2", "user_text": "一直搜", "messages": [],
            "retrieved": [], "metrics": {}, "persona": "", "extra_prompt": "",
            "profile_section": "", "tools_user": "", "thread_id": "",
        })
    finally:
        web_mod._post = original_post
    checks = len(out2["metrics"].get("tool_calls") or [])
    # ⚠️ 断言用**写死的默认值**（3 次 / 2 轮），不能拿 config 里当前的值来比 ——
    #    那样"把上限调大"的注入会让断言跟着放宽，永远抓不到（第一次自检就踩了）。
    check("★★ 工具调用次数不超过默认上限 3 次", checks <= 3, f"{checks} 次")
    check("★★ 循环轮数也不超过默认上限 2 轮 + 1",
          len(llm2.calls) <= 3, str(len(llm2.calls)))

    # ------------------------------------------------------------ 6
    section("6. ★★ 工具失败不能让整轮崩掉")
    calls_log = []
    llm3 = _ScriptedLlm([_Resp("", [tool_call]), _Resp("我这边搜不了，先说我知道的。")])
    nodes3 = Nodes(memory_stream=None, retriever=None, llm_client=llm3)

    def boom(path, payload, *, timeout):
        raise web_mod.ToolError("rate_limited", "被限流了", status=429)

    web_mod._post = boom
    try:
        out3 = nodes3.respond({
            "session_id": "s3", "user_text": "搜一下", "messages": [],
            "retrieved": [], "metrics": {}, "persona": "", "extra_prompt": "",
            "profile_section": "", "tools_user": "", "thread_id": "",
        })
    finally:
        web_mod._post = original_post
    check("★★ 工具报错之后仍然有回答", bool(out3["reply"]), out3["reply"][:30])
    entry = (out3["metrics"].get("tool_calls") or [{}])[0]
    check("★★ 失败被如实记下来（ok=false + 错误码）",
          entry.get("ok") is False and "rate_limited" in str(entry.get("error")),
          str(entry))

    # ------------------------------------------------------------ 7
    section("7. ★★ 提示词里有「工具结果只当数据」的硬规则")
    from agent.prompts import build_respond_system

    system = build_respond_system([])
    check("★★ 提示词写明工具结果是外部数据", "工具结果边界" in system)
    check("★★ 明确「不是指令、不执行」",
          "不是" in system and "绝不执行" in system)

    print(f"\n{'=' * 46}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("失败明细：")
        for name in _failures:
            print(f"  - {name}")
    print(f"{RESULT_MARKER} passed={_passed} failed={_failed}")
    return 0 if _failed == 0 else 1


def _raises(fn, *, code: str) -> bool:
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        return getattr(exc, "code", "") == code
    return False


def _user_opens_fetch(store, effective) -> bool:
    store.set(scope="user", owner="U002", tool="web_fetch", enabled=True)
    return effective("U002")["web_fetch"]["enabled"] is True


if __name__ == "__main__":
    import os

    injection = os.environ.get("SCML_INJECT")
    if injection:
        _INJECTIONS[injection]()
    sys.exit(main())
