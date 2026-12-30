"""L1 现象层验收：零 LLM 统计 → 可溯源 → 进 L2 提示词（2026-10-23）。

## 这一批防什么

最容易做成假 L1 的三种方式：

1. 把 L1 写成**第二张摘要**（LLM 归纳）—— 那就不是统计垫底；
2. L1 写进库但**不参与 L2**（只是多了一张表）；
3. L1 悄悄混进常规检索，把“统计”当成“经验卡”注入回答。

本批断言分别打这三件事。

## 跑法

    python verify_l1.py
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
    "no_l1_write": lambda: _inject_no_l1_write(),
    "l1_not_in_prompt": lambda: _inject_l1_not_in_prompt(),
    "l1_in_normal_search": lambda: _inject_l1_in_normal_search(),
}


def _inject_no_l1_write() -> None:
    from memory.consolidator import Consolidator

    Consolidator._write_l1 = lambda self, pending, report, **kwargs: ({}, {})


def _inject_l1_not_in_prompt() -> None:
    from memory import card_extractor as ce

    original = ce._build_prompt
    ce._build_prompt = lambda material, l1_block=None: original(material, None)


def _inject_l1_in_normal_search() -> None:
    from store.condensed_store import CondensedStore

    original = CondensedStore.search

    def patched(self, query_emb, top_k=5, **kwargs):
        kwargs["include_l1"] = True
        return original(self, query_emb, top_k, **kwargs)

    CondensedStore.search = patched


class CaptureExtractor:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def extract_cards(self, material, llm_client, *, from_level="L0", cache=None,
                      l1_block=None, l1_ids=None):
        from memory.card_extractor import Card

        self.calls.append({
            "from_level": from_level,
            "l1_block": l1_block,
            "l1_ids": list(l1_ids or []),
        })
        return [
            Card(
                scenario="统计显示用户常问短问题",
                action="先给最短答案",
                result="用户继续追问",
                extraction_path=f"{from_level}→L2",
                source_refs=[str(r.get("id")) for r in material],
                l1_refs=list(l1_ids or []),
            )
        ], {"called_llm": True}


def main() -> int:
    from embedding import MockEmbedder
    from memory.consolidator import Consolidator
    from memory.memory_stream import MemoryStream
    from memory.phenomena import DOMAIN_L1_STAT, build_l1_stats
    from store.condensed_store import CondensedStore
    from store.log_store import LogStore

    tmp = Path(tempfile.mkdtemp(prefix="scml_l1_"))
    db = tmp / "l1.db"
    log = LogStore(db)
    condensed = CondensedStore(db)
    embedder = MockEmbedder()
    stream = MemoryStream(log_store=log, embedder=embedder)
    sid = "s-l1"

    section("1. 确定性统计（零 LLM）")
    texts = [
        ("今天好累，不想学习", "user_msg"),
        ("为什么我数学总是学不好", "user_msg"),
        ("我决定以后每天晚上十点之后不再看新内容", "user_msg"),
        ("那先歇会儿", "assistant_msg"),
        ("某门课确实容易搞混", "assistant_msg"),
        ("我还想问一下贝叶斯公式", "user_msg"),
        ("行，我给你讲", "assistant_msg"),
        ("不是，我指的是条件概率", "user_msg"),
    ]
    for text, kind in texts:
        stream.write(text, kind, session_id=sid, domain="study")
    records = log.query_by_session(sid, 100)
    stats = build_l1_stats(records, session_id=sid)
    check("★ 够材料时产出 L1 统计", stats is not None)
    check("★ 统计里有分母（总条数/用户条数）",
          "共 8 条" in (stats.content if stats else "")
          and "用户 5" in (stats.content if stats else ""),
          (stats.content if stats else ""))
    check("★ 统计里有问句比例",
          "疑问表达" in (stats.content if stats else ""),
          (stats.content if stats else ""))
    check("★ 统计里有决策/自我提及",
          "决策/计划" in (stats.content if stats else "")
          and "自我提及" in (stats.content if stats else ""))
    check("★ source_refs 指向真实 L0 记录",
          bool(stats and stats.record_ids)
          and all(str(r.get("id")) in stats.record_ids for r in records),
          str(stats.record_ids if stats else None))

    section("2. 写入 L1：domain=l1_stat，常规检索默认排除")
    l1_id = condensed.add(
        stats.content, list(embedder.embed(stats.content)), stats.record_ids,
        type="summary", domain=DOMAIN_L1_STAT, importance=0.35,
        extraction_path="L0→L1", meta=stats.meta, condensed_id="l1-test-fixed",
    )
    normal = condensed.search(embedder.embed(stats.content), top_k=10)
    check("★★ 常规检索不返回 L1", all(r["id"] != l1_id for r in normal),
          str([(r["id"], r.get("domain")) for r in normal]))
    explicit = condensed.search(
        embedder.embed(stats.content), top_k=10, include_l1=True
    )
    check("★ 显式 include_l1 才返回", any(r["id"] == l1_id for r in explicit))
    l1_rows = condensed.list_l1(sid)
    check("★ list_l1 可查、带 source_refs",
          len(l1_rows) == 1 and l1_rows[0]["source_refs"] == stats.record_ids)
    check("★ L1 的 extraction_path 是 L0→L1",
          l1_rows[0]["extraction_path"] == "L0→L1",
          str(l1_rows[0].get("extraction_path")))

    section("2b. L1 真的进了 L2 的提示词")
    from memory.card_extractor import _build_prompt

    prompt = _build_prompt(
        [{"type": "user_msg", "content": "今天好累"}],
        l1_block=stats.content,
    )
    check("★ 提示词含 L1 统计正文", stats.content in prompt)
    check("★ 提示词明确标了“确定性统计”", "确定性统计" in prompt)

    section("3. L2 提取时注入 L1 统计")
    db2 = tmp / "l2.db"
    log2 = LogStore(db2)
    cond2 = CondensedStore(db2)
    stream2 = MemoryStream(log_store=log2, embedder=embedder)
    sid2 = "s-l2"
    for text, kind in texts:
        stream2.write(text, kind, session_id=sid2, domain="study")
    extractor = CaptureExtractor()
    consolidator = Consolidator(
        log_store=log2, condensed_store=cond2, embedder=embedder,
        llm_client=object(), extractor=extractor,
    )
    report = consolidator.consolidate_window(sid2, mark=True)
    check("★ 本次巩固写了 L1 统计", report.l1_cards == 1, str(report.l1_cards))
    check("★ extractor 收到了 L1 正文",
          bool(extractor.calls) and "L1 现象" in (extractor.calls[0]["l1_block"] or ""),
          str(extractor.calls))
    check("★ extractor 收到 from_level=L0→L1",
          extractor.calls and extractor.calls[0]["from_level"] == "L0→L1",
          str(extractor.calls))
    check("★ extractor 收到 L1 id（可回链）",
          extractor.calls and extractor.calls[0]["l1_ids"],
          str(extractor.calls))
    l1_rows2 = cond2.list_l1(sid2)
    check("★★ L1 统计真的落库", len(l1_rows2) == 1, str(len(l1_rows2)))
    cards = [r for r in cond2.list_all() if r.get("domain") != DOMAIN_L1_STAT]
    check("★★ L2 卡标了 L0→L1→L2",
          cards and cards[0].get("extraction_path") == "L0→L1→L2",
          str([c.get("extraction_path") for c in cards]))
    check("★★ L2 卡 meta 带 l1_refs",
          cards and cards[0].get("meta", {}).get("l1_refs"),
          str(cards[0].get("meta") if cards else None))

    section("4. 幂等：同一批材料重放不堆 L1")
    consolidator.consolidate_window(sid2, mark=False)
    check("★ L1 仍只有 1 条", len(cond2.list_l1(sid2)) == 1,
          str(len(cond2.list_l1(sid2))))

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
