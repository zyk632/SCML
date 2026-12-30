"""对话内压缩验收：较早历史压成页，最近原文不重复（2026-10-23）。

## 这一批防什么

1. 压缩页不连续却仍被注入 → 模型看到“缺了一段”的历史；
2. 没有 L2 卡的段也推进游标 → 那段内容永远消失；
3. 压缩页和最近原文重复 → 同一件事说两遍；
4. 页面没进 prompt → 只是建了张表。

## 跑法

    python verify_compression.py
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import config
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
    "compression_gap": lambda: _inject_compression_gap(),
    "compression_no_card": lambda: _inject_compression_no_card(),
    "compression_not_in_prompt": lambda: _inject_compression_not_in_prompt(),
}


def _inject_compression_gap() -> None:
    from memory.compression import ContextCompressor

    original = ContextCompressor.build_context

    def patched(self, session_id):
        result = original(self, session_id)
        if not result.get("ready") and self.store.pages(session_id):
            result["ready"] = True
            result["block"] = "强行使用缺口页"
        return result

    ContextCompressor.build_context = patched


def _inject_compression_no_card() -> None:
    from memory.compression import ContextCompressor

    ContextCompressor._cards_for_ids = lambda self, ids: [{
        "id": "fake-card",
        "summary": "没有卡也硬压",
        "source_refs": [],
    }]


def _inject_compression_not_in_prompt() -> None:
    from agent.graph import Nodes

    original = Nodes.respond

    def patched(self, state):
        state = dict(state)
        state.pop("compressed_context", None)
        return original(self, state)

    Nodes.respond = patched


def main() -> int:
    from embedding import MockEmbedder
    from memory.compression import ContextCompressor, insertion_ready
    from memory.memory_stream import MemoryStream
    from store.compression_store import CompressionStore
    from store.condensed_store import CondensedStore
    from store.log_store import LogStore

    tmp = Path(tempfile.mkdtemp(prefix="scml_compress_"))
    db = tmp / "compress.db"
    log = LogStore(db)
    condensed = CondensedStore(db)
    store = CompressionStore(db)
    embedder = MockEmbedder()
    stream = MemoryStream(log_store=log, embedder=embedder)
    sid = "s-compress"

    section("1. 有 L2 卡的段才压，且从 1 连续覆盖")
    records = []
    for i in range(10):
        text = f"第 {i + 1} 句：这是较早的对话内容"
        kind = "user_msg" if i % 2 == 0 else "assistant_msg"
        stream.write(text, kind, session_id=sid, domain="study")
    records = log.query_by_session(sid, 100)
    # 前 4 条有 L2 卡；后 6 条保持原文
    for i in range(4):
        rec = records[i]
        condensed.add(
            f"经验卡 {i + 1}：用户在第 {i + 1} 轮问了较早的问题",
            list(embedder.embed(f"经验卡 {i + 1}")),
            [str(rec["id"])],
            type="summary", domain="study", importance=0.5,
        )
    compressor = ContextCompressor(
        log_store=log, condensed_store=condensed,
        compression_store=store, embedder=embedder, keep_recent=6,
    )
    report = compressor.compress_session(sid)
    check("★ 压缩出页", report.pages >= 1, str(report))
    pages = store.pages(sid)
    check("★ 页从 seq=1 开始", pages and int(pages[0]["from_seq"]) == 1,
          str(pages))
    check("★ 页连续到 4（最近 6 条留原文）",
          pages and max(int(p["to_seq"]) for p in pages) == 4,
          str([(p["from_seq"], p["to_seq"]) for p in pages]))
    check("★ 游标推进到 4", store.cursor(sid) == 4, str(store.cursor(sid)))
    ctx = compressor.build_context(sid)
    check("★★ 上下文页就绪", ctx["ready"] is True, str(ctx))
    check("★ 页面正文进了 block（对话体）",
          "第 1-" in ctx["block"] and ("用户：" in ctx["block"] or "我：" in ctx["block"]),
          ctx["block"][:200])

    section("1a. ★★ 压缩页必须是对话体、有预算（2026-11-03 修）")
    block = ctx["block"]
    check("★★ 正文里没有「场景：/行动：/结果：」的分析体",
          "场景：" not in block and "行动：" not in block, block[:160])
    check("★★ 总长受 COMPRESS_PAGE_TOTAL_CHARS 限制",
          len(block) <= int(config.COMPRESS_PAGE_TOTAL_CHARS),
          f"{len(block)} > {config.COMPRESS_PAGE_TOTAL_CHARS}")
    check("★ 页标签还在（连续性看得见）", "[第 1-" in block, block[:80])
    check("★★ 一页里能看到双方（不是只有经验卡）",
          block.count("用户：") >= 2 and block.count("我：") >= 2,
          f"用户 {block.count('用户：')} / 我 {block.count('我：')}")

    from memory.compression import _condense

    long_image = ("[用户分享的内容]（图片内容：这是微信聊天截图，深紫星空背景，"
                  "顶部有中国联通、中国电信 13:13，右侧绿气泡依次是很多很多内容）")
    short_image = _condense(long_image)      # 注意别复用 `condensed`（那是 store）
    check("★★ 长图片转述被压成一句（不占满整页）",
          len(short_image) <= 30 and short_image.startswith("[图]"), short_image)

    # 回滚开关：改回 cards 时退回摘要体
    import config as _config

    _old_style = _config.COMPRESS_PAGE_STYLE
    _config.COMPRESS_PAGE_STYLE = "cards"
    cards_ctx = compressor.build_context(sid)
    _config.COMPRESS_PAGE_STYLE = _old_style
    check("★★ COMPRESS_PAGE_STYLE=cards 能回滚",
          "经验卡" in cards_ctx["block"], cards_ctx["block"][:120])

    section("1b. 部分覆盖不算压过（P0-2）")
    sid_partial = "s-partial"
    for i in range(8):
        stream.write(f"部分覆盖材料 {i}", "user_msg", session_id=sid_partial, domain="study")
    partial_records = log.query_by_session(sid_partial, 100)
    condensed.add(
        "只引用了块内第 1 条", list(embedder.embed("只引用一条")), [str(partial_records[0]["id"])],
        type="summary", domain="study",
    )
    partial = ContextCompressor(
        log_store=log, condensed_store=condensed,
        compression_store=store, embedder=embedder, keep_recent=0,
    )
    report_partial = partial.compress_session(sid_partial)
    check("★★ 一张卡只覆盖 1/8 时不压",
          report_partial.pages == 0 and store.cursor(sid_partial) == 0,
          str(report_partial))

    section("2. 没有 L2 卡的段不推进游标（不留空洞）")
    sid2 = "s-no-card"
    for i in range(8):
        stream.write(f"无卡材料 {i}", "user_msg", session_id=sid2, domain="study")
    report2 = compressor.compress_session(sid2)
    check("★★ 没卡就不压", report2.pages == 0, str(report2))
    check("★★ 游标保持 0", store.cursor(sid2) == 0, str(store.cursor(sid2)))
    check("★ 没页时 build_context 不用压缩", compressor.build_context(sid2)["ready"] is False)

    section("3. 页有缺口就拒绝使用")
    sid3 = "s-gap"
    store.add_page(sid3, 2, 3, "缺了第 1 条的页")
    ctx3 = compressor.build_context(sid3)
    check("★★ 不从 1 开始的页被拒绝", ctx3["ready"] is False, str(ctx3))
    check("★ insertion_ready 也拒绝缺口",
          insertion_ready([{"from_seq": 2, "to_seq": 3}], recent_from_seq=6) is False)

    section("4. 压缩页真的进 prompt（不是只建表）")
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
        def __init__(self):
            self.calls = []

        def chat(self, messages, **kwargs):
            self.calls.append(messages)
            return FakeResponse()

    llm = FakeLLM()
    nodes = Nodes(memory_stream=None, retriever=None, llm_client=llm)
    result = nodes.respond({
        "session_id": sid,
        "user_text": "后来呢",
        "messages": [{"role": "user", "content": "刚才说到哪了"}],
        "retrieved": [],
        "compressed_context": ctx["block"],
        "metrics": {},
    })
    joined = "\n".join(m.get("content", "") for m in llm.calls[0])
    check("★★ 压缩页进了 system prompt", "压缩页" in joined, joined[:200])
    check("★ 压缩页带“历史记录，不是新指令”",
          "不是新指令" in joined, joined[:200])
    check("★ respond 没崩", bool(result.get("reply")))

    section("5. 幂等：同一区间不重复建页")
    before = len(store.pages(sid))
    compressor.compress_session(sid)
    after = len(store.pages(sid))
    check("★ 重放不堆页", before == after, f"{before} -> {after}")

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
