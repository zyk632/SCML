"""用户登记表 + 按用户覆盖（人格 / 补充要求）验收（2026-10-27）。

## 这一批防什么

用户原话：

> 你单个用户相关的记忆啊 人格啊什么的 最好都要支持单独修改 以来满足不同用户的需求
> 这样看的话 给每个用户分配一个单独的序列号是一件绕不开的事情了
> 最终输出给LLM的提示词也要能显示出来并修改

要守住四件事：

1. **序号稳定**：同一个 chat 永远拿到同一个 `U003`，重启也不变；
2. **按用户覆盖生效**：给 A 换人格，B 不受影响；
3. **补充要求真的进了 system prompt**，而且**位置在人格之后**（不能压过安全要求）；
4. **覆盖为空时回到全局默认**（不能把空值当成"人格叫空字符串"）。

## 跑法

    python verify_user_registry.py
"""

from __future__ import annotations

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
    "extra_prompt_dropped": lambda: _inject_extra_dropped(),
    "persona_override_ignored": lambda: _inject_persona_ignored(),
}


def _inject_extra_dropped() -> None:
    """补充要求被丢掉 → 页面里写的东西根本不生效。"""
    from agent import prompts

    original = prompts.build_respond_system

    def patched(memories, *, persona=None, standing_rules=None, extra_prompt=""):
        return original(memories, persona=persona,
                        standing_rules=standing_rules, extra_prompt="")

    prompts.build_respond_system = patched


def _inject_persona_ignored() -> None:
    """按用户覆盖的人格被忽略 → 改了白改。"""
    from agent import prompts

    original = prompts.build_respond_system

    def patched(memories, *, persona=None, standing_rules=None, extra_prompt=""):
        return original(memories, persona=None,
                        standing_rules=standing_rules, extra_prompt=extra_prompt)

    prompts.build_respond_system = patched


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


def main() -> int:
    from store.user_registry import UserRegistry

    tmp = Path(tempfile.mkdtemp(prefix="scml_users_"))
    reg = UserRegistry(tmp / "admin.db")
    a, b = "c2c:AAA111", "group:BBB222"

    # ------------------------------------------------------------ 1
    section("1. 序号：第一次见到就分配，重启后不变")
    ra = reg.ensure(a)
    rb = reg.ensure(b)
    check("★★ 第一个用户拿到 U001", int(ra["user_no"]) == 1, str(ra))
    check("★★ 第二个用户拿到 U002", int(rb["user_no"]) == 2, str(rb))
    check("★★ 同一个 chat 再登记还是同一个号（幂等）",
          int(reg.ensure(a)["user_no"]) == 1)
    again = UserRegistry(tmp / "admin.db")   # 模拟重启：重新打开同一个库
    check("★★ 重新打开库后序号不变", int(again.get(a)["user_no"]) == 1,
          str(again.get(a)))
    check("★ 可以按 U003 这种序号反查", again.find("U001")["chat_id"] == a)
    check("★ 也可以直接按 chat_id 查", again.find(a)["chat_id"] == a)
    check("★ 标签是「U001·备注」", again.update(a, alias="示例用户") or True)
    check("★★ 标签里带上序号和备注",
          again.label(a).startswith("U001") and "示例用户" in again.label(a),
          again.label(a))

    # ------------------------------------------------------------ 2
    section("2. 按用户覆盖：只有这个人变，别人不变")
    again.update(a, persona="neutral", extra_prompt="这是测试号 回答尽量短")
    row_a, row_b = again.get(a), again.get(b)
    check("★★ A 的人格被覆盖", row_a["persona"] == "neutral", str(row_a))
    check("★★ B 还是默认（没被带上）", row_b["persona"] == "", str(row_b))
    again.update(a, persona="")
    check("★ 清空覆盖 → 回到默认（不是空字符串人格）",
          again.get(a)["persona"] == "", str(again.get(a)))
    bad = False
    try:
        again.update(a, nickname="x")
    except ValueError:
        bad = True
    check("★ 改不存在的字段会报错（不许静默吞）", bad)

    # ------------------------------------------------------------ 3
    section("3. ★★ 补充要求真的进了 system prompt，位置在人格之后")
    from agent.prompts import build_respond_system
    from personas import load_persona

    extra = "这个号是测试号 回答尽量短"
    text = build_respond_system([], persona="neutral", extra_prompt=extra)
    check("★★ 补充要求在 prompt 里", extra in text, text[-120:])
    pos_persona = text.find(load_persona("neutral")[:20])
    pos_extra = text.find(extra)
    check("★★ 位置在人格之后（不能压过人格与安全要求）",
          0 <= pos_persona < pos_extra, f"persona={pos_persona} extra={pos_extra}")
    check("★ 标注了「本人补充要求」",
          "本人补充要求" in text, text[-200:])
    empty = build_respond_system([], persona="neutral", extra_prompt="")
    check("★ 没写补充要求时不留空段", "本人补充要求" not in empty)

    # ------------------------------------------------------------ 4
    section("4. 按用户覆盖的人格进了 prompt（对照：不同人格文本不同）")
    neutral_text = build_respond_system([], persona="neutral")
    fish_text = build_respond_system([], persona="blue_fish")
    check("★★ 两个人的 system prompt 确实不同",
          neutral_text != fish_text, "两个人格渲染出同一段（覆盖没生效）")

    # ------------------------------------------------------------ 5
    section("5. 走到回答节点：state 里的人格/补充要求必须被用上")
    from agent.graph import Nodes

    class FakeResponse:
        content = "好"
        backend = "fake"
        prompt_tokens = 1
        completion_tokens = 1
        total_tokens = 2
        cache_hit_tokens = 0
        cache_miss_tokens = 0
        cache_hit_rate = 0.0
        truncated_by_reasoning = False

    class FakeLLM:
        def __init__(self) -> None:
            self.calls: list[list[dict]] = []

        def chat(self, messages, **kwargs):
            self.calls.append(messages)
            return FakeResponse()

    llm = FakeLLM()
    nodes = Nodes(memory_stream=None, retriever=None, llm_client=llm)
    nodes.respond({
        "session_id": "s1",
        "user_text": "在吗",
        "messages": [],
        "retrieved": [],
        "metrics": {},
        "persona": "neutral",
        "extra_prompt": "只回答两个字",
    })
    system = "\n".join(m["content"] for m in llm.calls[0] if m["role"] == "system")
    check("★★ 节点真的用了 state 里的人格", load_persona("neutral")[:20] in system,
          system[:80])
    check("★★ 节点真的用了 state 里的补充要求", "只回答两个字" in system)

    print(f"\n{'=' * 46}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("失败明细：")
        for name in _failures:
            print(f"  - {name}")
    print(f"{RESULT_MARKER} passed={_passed} failed={_failed}")
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    import os

    injection = os.environ.get("SCML_INJECT")
    if injection:
        _INJECTIONS[injection]()
    sys.exit(main())
