"""常驻偏好（Standing Rules）验收。

核心：不靠检索。用户问一个和“标点”毫无关系的问题，常驻规则仍必须进 prompt。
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


def check(name: str, condition: bool, detail: str = "") -> None:
    global _passed, _failed
    if condition:
        _passed += 1
        print(f"  [OK]   {name}")
    else:
        _failed += 1
        _failures.append(name)
        print(f"  [FAIL] {name}  {detail}")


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
    def __init__(self):
        self.calls = []

    def chat(self, messages, **kwargs):
        self.calls.append(messages)
        return FakeResponse()


_INJECTIONS = {
    "forecast_becomes_rule": lambda: _inject_forecast(),
    "rules_not_injected": lambda: _inject_rules_not_injected(),
}


def _inject_rules_not_injected() -> None:
    """常驻偏好被丢掉 → 回答 prompt 里看不到它。"""
    import agent.prompts as prompts

    original = prompts.build_respond_system

    def patched(memories, *, persona=None, standing_rules=None):
        return original(memories, persona=persona, standing_rules=[])

    prompts.build_respond_system = patched


def _inject_forecast() -> None:
    """退回"只要句子里有「以后」就收成规则"（把打算当成指令）。"""
    import re

    from memory import standing_rules as sr

    sr._EXPLICIT = re.compile(r"(以后|每次|记住|从今往后|别再|不要再)")


def main() -> int:
    from store.log_store import LogStore
    from memory.standing_rules import capture, extract_rules, render, seed_base_rules

    with tempfile.TemporaryDirectory() as tmp:
        store = LogStore(Path(tmp) / "rules.db")

        rules = extract_rules("以后句号可以少打，尽量用空格断句")
        check("★★ 明确要求“少句号”能抽出规则",
              any(r["key"] == "style.punctuation" for r in rules), str(rules))
        chat_rules = extract_rules(
            "以后给你发聊天记录并问你怎么看，主要盯着问题回答，不用每句话都分析"
        )
        check("★★ 发聊天记录时“只看问题”能抽出规则",
              any(r["key"] == "response.chat_log" for r in chat_rules),
              str(chat_rules))
        media_text = (
            "[用户分享的内容]\\n（图片内容：聊天截图里写“以后你和别人打交道”"
            "“以后少用句号”）"
        )
        check("★★ 图片 OCR 里的“以后”不当成常驻规则",
              extract_rules(media_text) == [], str(extract_rules(media_text)))
        # ★ 2026-10-27 真机：用户说"我还想着我设计的这个记忆系统**以后**能在
        #   具身智能上起到大作用" —— 那是他的打算，却被存成了常驻规则，
        #   之后每轮都被当"用户偏好"注入。
        forecast = "我还想着我设计的这个记忆系统以后能在具身智能上起到大作用"
        check("★★ 陈述将来打算（以后能/以后会）→ 不是常驻规则",
              extract_rules(forecast) == [], str(extract_rules(forecast)))
        check("★ 疑问句（你以后会忘了我吗）→ 不是常驻规则",
              extract_rules("你以后会忘了我吗") == [], str(extract_rules("你以后会忘了我吗")))
        check("★★ 真的要求（以后说话别绕弯子）→ 才收成规则",
              any(r["key"].startswith("custom.")
                  for r in extract_rules("以后说话别绕弯子")),
              str(extract_rules("以后说话别绕弯子")))
        capture(store, "以后句号可以少打，尽量用空格断句", source_ref="l0-1")
        active = store.list_standing_rules()
        check("★★ 规则写进 active 列表", len(active) == 1, str(active))
        check("★ 规则带来源", "l0-1" in str(active[0].get("source_refs")), str(active))

        rendered = render(active)
        check("★★ 渲染出“少用句号”", "句号" in rendered and "空格" in rendered,
              rendered)

        # 更新：同 key 旧 active 必须失效，不能两条同时生效。
        capture(store, "现在可以正常用句号了，不用再刻意少打")
        active2 = store.list_standing_rules()
        check("★★ 用户恢复标点后旧规则失效",
              all("少用" not in r["value"] for r in active2), str(active2))
        check("★★ 不会同时留两条 style.punctuation",
              sum(1 for r in active2 if r["key"] == "style.punctuation") <= 1,
              str(active2))

        # 再加回来，测试“每轮都注入”而不是检索命中。
        capture(store, "以后还是少用句号，空格断句")
        rules_now = store.list_standing_rules()
        old_rule_id = rules_now[0]["rule_id"]
        capture(store, "以后少用标点，句号也别用了")
        rules_after = store.list_standing_rules()
        check("★★ 同 key 更新是原地覆盖，不新开一条",
              len(rules_after) == 1
              and rules_after[0]["rule_id"] == old_rule_id,
              str(rules_after))

        # 继承/覆盖：global < user < thread；不同 key 继续继承。
        store.put_standing_rule("style.tone", "基类：正式", scope="global")
        store.put_standing_rule("style.tone", "用户：随便", scope="user")
        store.put_standing_rule(
            "style.tone", "线程：更随便", scope="thread", owner_id="t-1"
        )
        store.put_standing_rule("style.emoji", "基类：可以用表情", scope="global")
        base = {r["key"]: r["value"] for r in store.effective_standing_rules("t-2")}
        override = {r["key"]: r["value"] for r in store.effective_standing_rules("t-1")}
        check("★★ 线程没有覆盖时，用户规则覆盖 global",
              base.get("style.tone") == "用户：随便", str(base))
        check("★★ 线程规则覆盖用户规则",
              override.get("style.tone") == "线程：更随便", str(override))
        check("★★ 没有同名 key 时继续继承 global",
              base.get("style.emoji") == "基类：可以用表情", str(base))
        check("★★ thread-1 的覆盖不影响 thread-2",
              base.get("style.tone") != override.get("style.tone"), str(base))

        # 明确说“这个项目里” → 写线程级，不污染用户级。
        class _Stream:
            log_store = store

            @staticmethod
            def write(text, kind, session_id=None, **kwargs):
                return "l0-thread-rule"

        from agent.graph import Nodes as _Nodes

        _Nodes(_Stream(), None).remember({
            "user_text": "这个项目里以后少用句号",
            "session_id": "s-thread-rule",
            "thread_id": "t-thread-rule",
        })
        thread_rules = store.list_standing_rules("thread", "t-thread-rule")
        check("★★ 说“这个项目里”会写成线程级规则",
              len(thread_rules) == 1, str(thread_rules))
        check("★★ 线程级规则不污染用户级",
              all(r["owner_id"] == "" for r in store.list_standing_rules("user")),
              str(store.list_standing_rules("user")))

        # 基类行为：跨会话、所有用户。
        seed_base_rules(store)
        effective = {r["key"]: r for r in store.effective_standing_rules("")}
        check("★★ 基类里有“先倾听再回应”",
              "response.listening" in effective
              and effective["response.listening"]["scope"] == "global",
              str(effective.get("response.listening")))
        check("★★ 基类里有“只发图也主动给简短看法”",
              "response.share_take" in effective
              and effective["response.share_take"]["scope"] == "global",
              str(effective.get("response.share_take")))
        check("★★ 基类里有常识门槛（别人的东西和用户无关）",
              "response.common_sense" in effective
              and "二创" in effective["response.common_sense"]["value"],
              str(effective.get("response.common_sense"))[:60])
        check("★★ 基类里有「评价的是那句话，不是你这个人」",
              "response.feedback_reading" in effective
              and "那句话" in effective["response.feedback_reading"]["value"],
              str(effective.get("response.feedback_reading"))[:60])
        check("★★ 基类里有“接住后追问一句”",
              "response.followup" in effective
              and effective["response.followup"]["scope"] == "global",
              str(effective.get("response.followup")))
        # ★ 2026-10-26：分享规则必须**分两支**（聊天记录 / 材料）。
        #   用户实测：朋友发来审稿意见，机器人一条气泡回了 222 字逐条分析；
        #   他要的是"看完了，然后问他怎么了"或一句十来字的看法。
        #   这条断言守的是**规则文本本身**——只改裁剪长度兜不住行为。
        share_value = str((effective.get("response.share_take") or {}).get("value") or "")
        material_value = str(
            (effective.get("response.material_take") or {}).get("value") or ""
        )
        check("★★ 分享规则区分「材料」和「聊天记录」（两条规则各管一摊）",
              "聊天记录" in share_value and "材料" in material_value,
              f"{share_value[:30]} | {material_value[:30]}")
        check("★★ 材料型：不要自动分析 + 一句十来字",
              "别自动分析" in material_value and "十来" in material_value,
              material_value[:60])
        check("★★ 材料型：先说自己感受，再抛疑问把话头交回去",
              "感受" in material_value and "疑问" in material_value,
              material_value[:60])

        from agent.graph import Nodes

        llm = FakeLLM()
        nodes = Nodes(
            memory_stream=type("S", (), {"log_store": store})(),
            retriever=None, llm_client=llm,
        )
        nodes.respond({
            "session_id": "s1",
            "user_text": "今天天气怎么样",
            "messages": [],
            "retrieved": [],
            "compressed_context": "",
            "timeline_context": "",
            "metrics": {},
        })
        system = "\n".join(
            m["content"] for m in llm.calls[0] if m.get("role") == "system"
        )
        check("★★ 和标点无关的问题也注入常驻规则",
              "用户常驻偏好" in system and "少用句号" in system, system[-400:])
        check("★★ 基类“先倾听/再追问”也进了回答 prompt",
              "先听完" in system or "不要每条都回" in system
              or "如果有自然的具体点" in system,
              system[-500:])
        check("★★ “分享时给看法”进了 prompt（聊天记录那支，2026-10-26 改写后仍要在）",
              "聊天记录" in system and "看法" in system,
              system[-500:])
        check("★ 常驻规则不依赖记忆检索命中",
              "记忆开始" not in system or "少用句号" in system, system[-300:])

    print(f"\n{'=' * 46}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failed:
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
