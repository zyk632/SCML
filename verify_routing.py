"""记忆路由验收：不是每句话都翻长期记忆（2026-10-23 主线）。

## 这一批防什么

审计的主结论是"只在该记忆时记忆，只在该检索时检索"。
如果 `Nodes.retrieve` 对"在吗/帮我写个排序"也跑分层检索：

- 白算一次 embedding；
- 把无关 L0/L2 塞进上下文；
- 用户看到的回答更容易跑偏。

但**漏检比多检更糟**（用户对"你忘了"极其敏感），
所以路由必须保守：只跳过明显不需要的，拿不准默认检索。

## 跑法

    python verify_routing.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

_passed = 0
_failed = 0
_failures: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    global _passed, _failed
    if condition:
        _passed += 1
        print(f"  [OK]   {name}")
    else:
        _failed += 1
        _failures.append(name)
        print(f"  [FAIL] {name}  {detail}")


def section(title: str) -> None:
    print(f"\n=== {title} ===")


_INJECTIONS = {
    "always_skip_memory": lambda: _inject_always_skip(),
    "never_skip_memory": lambda: _inject_never_skip(),
    "domain_means_standalone": lambda: _inject_domain_means_standalone(),
}


def _inject_domain_means_standalone() -> None:
    """退回"看到领域词就判自足"（审计 P1-1 的老毛病）。

    → "这个代码继续""数学复习计划呢" 会被判成完全不检索，
    用户问的是"接着上面那个"却答得像失忆。
    """
    from memory import routing

    routing._context_dependent = lambda text: False


def _inject_always_skip() -> None:
    """所有句子都判成"不需要记忆" → 需要记忆的句子也不检索。"""
    from memory import routing

    routing.route_query = lambda text: routing.QueryRoute(False, "no_memory", "注入")


def _inject_never_skip() -> None:
    """所有句子都判成"需要记忆" → 寒暄也白跑检索。"""
    from memory import routing

    routing.route_query = lambda text: routing.QueryRoute(True, "memory", "注入")


class SpyRetriever:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def retrieve_layered(self, query, **kwargs):
        self.calls.append((query, kwargs))
        return {
            "hits": [],
            "layer": "log",
            "drilldown": False,
            "condensed_available": 0,
        }


def main() -> int:
    from agent.graph import Nodes
    from memory.routing import route_query

    section("1. 明确需要记忆")
    for text in (
        "你还记得我上次说的面试吗",
        "我之前说过我喜欢吃辣",
        "你答应帮我看看简历的",
        "那天那个事后来怎么样了",
        "我最近在准备考试",
        "我室友又半夜打游戏",
    ):
        result = route_query(text)
        check(f"需要记忆：{text}", result.needs_memory,
              f"kind={result.kind} reason={result.reason}")

    section("2. 明显不需要记忆")
    for text in (
        "在吗",
        "嗯",
        "哈哈",
        "今天好累",
        "C 语言指针怎么理解",
        "帮我写一个 Python 排序",
        "解释一下什么是时间复杂度",
        "翻译一下这句话",
    ):
        result = route_query(text)
        check(f"不需要记忆：{text}", not result.needs_memory,
              f"kind={result.kind} reason={result.reason}")

    section("2b. Context Plan：不同历史渠道分别开关（P0-3）")
    from memory.routing import context_plan

    self_contained = context_plan("帮我写一个 Python 排序")
    local = context_plan("然后呢")
    long_term = context_plan("你还记得我上次说的面试吗")
    check("★★ 自足问题不带压缩页",
          self_contained["compressed_page"] is False, str(self_contained))
    check("★★ 「然后呢」保留最近/压缩上下文，但不做长期检索",
          local["route"] == "local_context"
          and local["compressed_page"] is True
          and local["semantic_memory"] is False,
          str(local))
    check("★ 长期记忆问题才做语义检索",
          long_term["semantic_memory"] is True, str(long_term))

    # ------------------------------------------------------------ 2c
    #
    # 审计 P1-1（2026-10-26 修）：旧规则"看到代码/数学这类词就判自足、
    # 完全不检索"会把**依赖上文**的话判死。真正的判据是有没有指代/承接。
    section("2c. ★★ 领域词 ≠ 自足：依赖上文的句子不能被判成'不检索'")

    for text in ("这个代码继续", "数学复习计划呢", "这个函数你先别动"):
        result = route_query(text)
        check(f"★★ 含领域词但依赖上文 → 不能判自足：{text}",
              result.kind != "no_memory",
              f"kind={result.kind} reason={result.reason}")

    for text in ("这个代码继续", "数学复习计划呢"):
        plan = context_plan(text)
        check(f"★★ 这类话仍保留压缩页上下文：{text}",
              plan["compressed_page"] is True, str(plan))

    # 反例：真的自足、也没有指代的，仍然不检索（别把这条修反了）
    for text in ("帮我写一个 Python 排序", "解释一下什么是时间复杂度"):
        result = route_query(text)
        check(f"★ 真自足、无指代 → 仍然不检索：{text}",
              result.kind == "no_memory",
              f"kind={result.kind} reason={result.reason}")

    section("3. 拿不准时保守检索")
    for text in (
        "我明天要去面试",
        "你觉得我该怎么选",
        "这个方案你觉得整体靠谱吗",
    ):
        result = route_query(text)
        check(f"默认检索：{text}", result.needs_memory,
              f"kind={result.kind} reason={result.reason}")

    section("4. 接进主路径：不需要记忆时不调检索器")
    spy = SpyRetriever()
    nodes = Nodes(memory_stream=None, retriever=spy, llm_client=object())
    result = nodes.retrieve({
        "session_id": "s1",
        "user_text": "在吗",
        "memory_ids": [],
    })
    check("★ 寒暄没有调用 retriever", spy.calls == [], str(spy.calls))
    check("★ 结果为空", result.get("retrieved") == [], str(result.get("retrieved")))
    check("★ source_layer 仍是 log", result.get("source_layer") == "log")
    check("★ metrics 标记 retrieval_skipped",
          (result.get("metrics") or {}).get("retrieval_skipped") is True)
    check("★ metrics 记了路由原因",
          bool((result.get("metrics") or {}).get("memory_route_reason")))

    section("5. 需要记忆时仍走原检索")
    spy2 = SpyRetriever()
    nodes2 = Nodes(memory_stream=None, retriever=spy2, llm_client=object())
    result2 = nodes2.retrieve({
        "session_id": "s2",
        "user_text": "你还记得我上次说的那个面试吗",
        "memory_ids": [],
    })
    check("★ 需要记忆时 retriever 被调用", len(spy2.calls) == 1, str(spy2.calls))
    check("★ 没有标记 retrieval_skipped",
          (result2.get("metrics") or {}).get("retrieval_skipped") is False)
    check("★ 路由 kind=memory",
          (result2.get("metrics") or {}).get("memory_route") == "memory")

    section("6. 技术问题不被误判为记忆")
    spy3 = SpyRetriever()
    nodes3 = Nodes(memory_stream=None, retriever=spy3, llm_client=object())
    nodes3.retrieve({"session_id": "s3", "user_text": "C 语言指针怎么理解", "memory_ids": []})
    check("★ 技术问题没有调用 retriever", spy3.calls == [], str(spy3.calls))

    print(f"\n{'=' * 46}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("失败明细：")
        for name in _failures:
            print(f"  - {name}")
    print(f"SCML-VERIFY passed={_passed} failed={_failed}")
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    import os

    injection = os.environ.get("SCML_INJECT")
    if injection:
        _INJECTIONS[injection]()
    sys.exit(main())
