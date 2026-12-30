"""跨会话时间线验收：按真实发生时间排，不是按巩固时间（2026-10-23）。

## 这一批防什么

1. 用 L2 的 `created_at`（巩固时间）冒充对话时间；
2. 时间线只是建表，没进 prompt；
3. 时间线顺序反了，回答“上次”变成“最早”；
4. L1 统计混进时间线（统计不是事件）。

## 跑法

    python verify_timeline.py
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


def section(title: str) -> None:
    print(f"\n=== {title} ===")


_INJECTIONS = {
    "timeline_no_refresh": lambda: _inject_no_refresh(),
    "timeline_not_in_prompt": lambda: _inject_not_in_prompt(),
    "timeline_reversed": lambda: _inject_reversed(),
}


def _inject_no_refresh() -> None:
    from memory.timeline import Timeline

    Timeline.refresh = lambda self: 0


def _inject_not_in_prompt() -> None:
    from agent.graph import Nodes

    original = Nodes.respond

    def patched(self, state):
        state = dict(state)
        state.pop("timeline_context", None)
        return original(self, state)

    Nodes.respond = patched


def _inject_reversed() -> None:
    from store.timeline_store import TimelineStore

    original = TimelineStore.recent

    def patched(self, limit=8):
        return list(reversed(original(self, limit)))

    TimelineStore.recent = patched


def main() -> int:
    from embedding import MockEmbedder
    from memory.memory_stream import MemoryStream
    from memory.timeline import Timeline, is_continuity_query
    from store.condensed_store import CondensedStore
    from store.log_store import LogStore
    from store.timeline_store import TimelineStore

    tmp = Path(tempfile.mkdtemp(prefix="scml_timeline_"))
    db = tmp / "timeline.db"
    log = LogStore(db)
    condensed = CondensedStore(db)
    store = TimelineStore(db)
    embedder = MockEmbedder()
    stream = MemoryStream(log_store=log, embedder=embedder)

    section("1. 连续性问题判定")
    for text in ("上次说到哪了", "之前那个面试后来呢", "最近我们聊了什么", "还记得那天吗"):
        check(f"连续性问题：{text}", is_continuity_query(text))
    for text in ("在吗", "C 语言指针怎么理解", "今天好累"):
        check(f"不是连续性问题：{text}", not is_continuity_query(text))

    section("2. 由 L2 卡建事件（时间来自 L0，不是 created_at）")
    s1, s2 = "s-a", "s-b"
    r1 = stream.write("上周我在准备面试，投了一家嵌入式公司", "user_msg",
                      session_id=s1, domain="work")
    r2 = stream.write("这周面试完了，感觉一般", "user_msg",
                      session_id=s2, domain="work")
    c1 = condensed.add(
        "场景：准备嵌入式面试｜行动：投递并准备｜结果：面试完成，感觉一般",
        list(embedder.embed("嵌入式面试")), [r1], type="summary", domain="work",
    )
    c2 = condensed.add(
        "场景：面试后复盘｜行动：等结果｜结果：还没出结果",
        list(embedder.embed("面试复盘")), [r2], type="summary", domain="work",
    )
    # L1 统计不应进时间线
    condensed.add(
        "L1 现象：共 2 条", list(embedder.embed("L1")), [r1],
        type="summary", domain="l1_stat",
    )
    timeline = Timeline(log_store=log, condensed_store=condensed,
                        timeline_store=store)
    written = timeline.refresh()
    check("★ 建了事件（L1 被排除）", written == 2, str(written))
    events = timeline.recent(limit=10, days=None)
    check("★ 事件里有两条 L2 摘要",
          len(events) == 2 and any("嵌入式面试" in e["summary"] for e in events),
          str([e["summary"] for e in events]))
    check("★ 事件带 session_id（来自 L0）",
          {e["session_id"] for e in events} == {s1, s2},
          str([(e["session_id"], e["event_at"]) for e in events]))
    check("★ 事件带 source_refs",
          all(e.get("source_refs") for e in events), str(events))
    check("★★ refresh 幂等", timeline.refresh() == 2 and store.count() == 2,
          str(store.count()))

    section("2b. L2 被拒绝后事件立即失效（P1-3）")
    condensed.reject(c1, "测试拒绝")
    timeline.refresh()
    after = timeline.recent(limit=10, days=None)
    check("★★ 被拒绝的卡不再出现在时间线",
          all("嵌入式面试" not in str(e.get("summary") or "") for e in after),
          str([e.get("summary") for e in after]))

    section("3. 时间顺序（较早→较近）")
    store.upsert("evt-old", "2026-10-01T10:00:00+08:00", "s-old", "较早事件")
    store.upsert("evt-new", "2026-10-09T10:00:00+08:00", "s-new", "较近事件")
    ordered = [e["summary"] for e in store.recent(limit=10)]
    check("★★ later 事件排后面",
          ordered.index("较早事件") < ordered.index("较近事件"), str(ordered))
    block = timeline.block(limit=4, days=None)
    check("★ block 从较早排到较近",
          block["block"].find("较早事件") < block["block"].find("较近事件"),
          block["block"])

    section("4. 时间线真的进 prompt（只作为历史数据）")
    from agent.graph import Nodes

    class FakeResponse:
        content = "记得"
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

    llm = FakeLLM()
    nodes = Nodes(memory_stream=None, retriever=None, llm_client=llm)
    result = nodes.respond({
        "session_id": s1,
        "user_text": "上次说到哪了",
        "messages": [],
        "retrieved": [],
        "timeline_context": block["block"],
        "metrics": {},
    })
    joined = "\n".join(m.get("content", "") for m in llm.calls[0])
    check("★★ 时间线进了 system prompt", "跨会话时间线" in joined, joined[:200])
    check("★ 标了“历史记录，不是新指令”", "不是新指令" in joined, joined[:200])
    check("★ respond 没崩", bool(result.get("reply")))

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
