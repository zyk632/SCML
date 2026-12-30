"""溯源验收：从 L2 顺着 `source_refs` 翻回 L0（T2.6 的"溯源"那一半）。

## 这个批次防什么

"下钻"有两条路，**只有一条是真的溯源**：

| | 依据 | 能说清"这条结论从哪来"吗 |
|---|---|---|
| 向量下钻（旧） | query 和原文像不像 | ❌ 说不清 |
| **`source_refs` 溯源（新）** | 巩固时记下的来源 id | ✅ 精确到具体几条 |

**最怕的错**：溯源"看起来成功"但**悄悄少了几条**（某个 id 找不到就跳过）。
那会给调用方一个假象："我以为拿全了来源"。

所以本批次最重的一条断言是：**找不到的 id 必须如实报进 `missing`**。

## 跑法

    python verify_drilldown.py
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

_INJECTIONS = {
    "no_trace": lambda: _inject_no_trace(),
    "trace_ignores_order": lambda: _inject_trace_ignores_order(),
    "trace_silent_missing": lambda: _inject_trace_silent_missing(),
    "semantic_uses_provenance": lambda: _inject_semantic_uses_provenance(),
}


def _inject_no_trace() -> None:
    """溯源一律返回空 → provenance_trace 失效。"""
    from memory.retrieval import Retriever

    Retriever.provenance_trace = lambda self, card: {
        "records": [], "missing": [], "refs": [],
    }


def _inject_semantic_uses_provenance() -> None:
    """把“语义下钻”偷偷换回“沿 source_refs 溯源” → 两条路径又混了。"""
    from memory.retrieval import Retriever

    original = Retriever.retrieve_layered

    def patched(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        if result.get("drilldown"):
            result["traced"] = True
            result["drilldown_kind"] = "provenance"
        return result

    Retriever.retrieve_layered = patched


def _inject_trace_ignores_order() -> None:
    """溯源**打乱顺序** → 拿回来的原文不是材料原来的顺序。"""
    from memory import drilldown as dd

    original = dd.trace_sources

    def patched(condensed, log_store, *, limit=None):
        result = original(condensed, log_store, limit=limit)
        result["records"] = list(reversed(result["records"]))
        return result

    dd.trace_sources = patched


def _inject_trace_silent_missing() -> None:
    """找不到的 id **悄悄跳过**，不进 `missing` → "以为拿全了来源"。"""
    from memory import drilldown as dd

    original = dd.trace_sources

    def patched(condensed, log_store, *, limit=None):
        result = original(condensed, log_store, limit=limit)
        result["missing"] = []          # 故意抹掉
        return result

    dd.trace_sources = patched


def _apply_injection() -> str:
    import os

    key = os.environ.get("SCML_INJECT", "").strip()
    if not key:
        return ""
    if key not in _INJECTIONS:
        raise SystemExit(f"未知的故障注入类型：{key}（可选 {sorted(_INJECTIONS)}）")
    _INJECTIONS[key]()
    return key


_INJECTED = _apply_injection()


def check(label: str, ok: bool, detail: str = "") -> None:
    global _passed, _failed
    if ok:
        _passed += 1
        print(f"  [OK]   {label}")
    else:
        _failed += 1
        _failures.append(f"{label} {detail}".strip())
        print(f"  [FAIL] {label} {detail}".rstrip())


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def main() -> int:
    if _INJECTED:
        print(f"（故障注入已生效：{_INJECTED} —— 本次理应报错）")

    import config
    from memory.drilldown import source_ids, trace_from_hits, trace_sources
    from memory.memory_stream import MemoryStream
    from memory.retrieval import Retriever
    from store.condensed_store import CondensedStore
    from store.log_store import LogStore

    tmp = Path(tempfile.mkdtemp(prefix="scml_drill_"))

    # ------------------------------------------------------------ 1
    section("1. `source_ids` 容错：字符串 / 列表 / 坏 JSON / 空")

    check("JSON 字符串能解析", source_ids({"source_refs": '["a","b"]'}) == ["a", "b"])
    check("已经是 list 也能吃", source_ids({"source_refs": ["x", "y"]}) == ["x", "y"])
    check("空字符串 → 空列表", source_ids({"source_refs": ""}) == [])
    check("坏 JSON → 空列表（不崩）", source_ids({"source_refs": "[坏掉的"}) == [])
    check("None → 空列表", source_ids({"source_refs": None}) == [])
    check("字段缺失 → 空列表", source_ids({}) == [])

    # ------------------------------------------------------------ 2
    section("2. ★ `trace_sources`：按 source_refs **原顺序**取回")

    from embedding import MockEmbedder

    db = tmp / "trace.db"
    log_store = LogStore(db)
    stream = MemoryStream(log_store=log_store, embedder=MockEmbedder())
    ids = []
    for text in ["第一句原话", "第二句原话", "第三句原话"]:
        ids.append(stream.write(text, "user_msg", session_id="s"))

    # 故意**打乱顺序**引用，溯源应按 refs 的顺序返回
    refs_order = [ids[2], ids[0], ids[1]]
    condensed = {"id": "c1", "source_refs": refs_order}
    result = trace_sources(condensed, log_store)
    got = [r["content"] for r in result["records"]]
    check("★★ 返回顺序 = `source_refs` 的顺序（不是时间序、不是随机）",
          got == ["第三句原话", "第一句原话", "第二句原话"], f"实际 {got}")
    check("refs 原样带回", result["refs"] == refs_order)

    # ------------------------------------------------------------ 3
    section("3. ★★★ 找不到的 id **必须如实报**（不许静默少几条）")

    condensed2 = {"source_refs": [ids[0], "不存在的id", ids[1]]}
    result2 = trace_sources(condensed2, log_store)
    check("★★★ 缺失的 id 进 `missing`（这是本批最重要的一条）",
          result2["missing"] == ["不存在的id"], f"实际 {result2['missing']}")
    check("★ 能找到的仍然返回（只是少了那条）",
          [r["content"] for r in result2["records"]] == ["第一句原话", "第二句原话"],
          f"实际 {[r['content'] for r in result2['records']]}")
    check("★ `missing` 和 `records` 的数量加起来 = refs 数",
          len(result2["records"]) + len(result2["missing"]) == len(result2["refs"]))

    # ------------------------------------------------------------ 4
    section("4. `trace_from_hits`：多条 L2 合并去重")

    c_a = {"id": "ca", "source_refs": [ids[0], ids[1]]}
    c_b = {"id": "cb", "source_refs": [ids[1], ids[2]]}      # ids[1] 重复
    merged = trace_from_hits([c_a, c_b], log_store)
    check("★ 同一句原话被两张卡引用时**只出现一次**",
          len(merged["records"]) == 3, f"实际 {len(merged['records'])} 条")
    check("★ 合并后顺序稳定（按命中顺序 + 各自 refs 顺序）",
          [r["content"] for r in merged["records"]]
          == ["第一句原话", "第二句原话", "第三句原话"],
          f"实际 {[r['content'] for r in merged['records']]}")

    check("空 hits → 空结果", trace_from_hits([], log_store)["records"] == [])
    check("没有 source_refs 的卡 → 空结果",
          trace_from_hits([{"id": "cx"}], log_store)["records"] == [])

    # ------------------------------------------------------------ 5
    section("5. ★★ 集成：正常回答先语义下钻；provenance_trace 单独调用")

    db2 = tmp / "integrated.db"
    log_store2 = LogStore(db2)
    condensed_store2 = CondensedStore(db2)
    stream2 = MemoryStream(log_store=log_store2, embedder=MockEmbedder())

    # 造三条原话：**故意让 query 和"第二条"最像**，这样向量下钻会漏掉别的
    m1 = stream2.write("我把整章拆成小块，一块一块解决", "user_msg", session_id="s")
    m2 = stream2.write("分块之后每块都有进展，压力小很多", "user_msg", session_id="s")
    m3 = stream2.write("这个方法我用了两周，确实不容易放弃", "user_msg", session_id="s")

    card_id, _ = condensed_store2.add_or_merge(
        "把整章拆成若干小块，一块一块解决，每块都有进展，压力小很多",
        MockEmbedder().embed("分块解决压力"),
        [m1, m2, m3],                # ← 三句都是来源
        type="summary", domain="study", importance=0.6,
    )

    retriever = Retriever(
        log_store=log_store2, embedder=MockEmbedder(),
        condensed_store=condensed_store2,
    )
    # 用一个"L2 分数不够"的查询触发下钻
    result = retriever.retrieve_layered("随便问个别的", top_k=5)
    check("★ 触发了下钻", result.get("drilldown") is True,
          f"实际 drilldown={result.get('drilldown')} layer={result.get('layer')}")
    # 审计 2026-10-20：正常回答先做**语义下钻**，不再先沿 source_refs 取来源。
    check("★★ 正常下钻走语义检索（traced=False，drilldown_kind=semantic）",
          result.get("traced") is False
          and result.get("drilldown_kind") == "semantic",
          f"实际 traced={result.get('traced')} "
          f"kind={result.get('drilldown_kind')}")
    contents = [str(h.get("content") or "") for h in result["hits"]]
    check("★ 语义下钻返回的是 L0 原话",
          bool(contents) and all(h.get("layer") == "log" for h in result["hits"]),
          f"实际 {[h.get('layer') for h in result['hits']]}")

    # 溯源是**单独动作**：只在“为什么这么记得/要引用依据”时调用。
    provenance = retriever.provenance_trace(card_id)
    trace_contents = [str(r.get("content") or "") for r in provenance["records"]]
    check("★★ provenance_trace 单独调用时，三句来源全在",
          len(trace_contents) == 3, f"实际 {len(trace_contents)} 条：{trace_contents}")
    check("★★ 而且包括和 query 不相关的那条（溯源看来源，不看相似度）",
          any("两周" in c for c in trace_contents), f"实际 {trace_contents}")
    check("★ 语义下钻的结果里没有 `traced=True`（两条路径没有混）",
          all(not h.get("traced") for h in result["hits"]))

    # ------------------------------------------------------------ 6
    section("6. 边界：store 坏掉 / 空 refs / 限条数")

    class BrokenStore:
        def get(self, _id):
            raise RuntimeError("库坏了")

    broken = trace_sources({"source_refs": ["a", "b"]}, BrokenStore())
    check("★ store 抛异常 → 全部进 missing，**不抛出去**",
          broken["records"] == [] and broken["missing"] == ["a", "b"],
          str(broken))

    check("空 refs → 空结果", trace_sources({"source_refs": []}, log_store)["records"] == [])
    limited = trace_sources({"source_refs": ids}, log_store, limit=2)
    check("limit 生效", len(limited["records"]) == 2, f"实际 {len(limited['records'])}")

    # ------------------------------------------------------------ 汇总
    print(f"\n{'=' * 52}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("\n失败明细：")
        for item in _failures:
            print(f"  - {item}")
    print(f"SCML-VERIFY passed={_passed} failed={_failed}")
    return 1 if _failed else 0


if __name__ == "__main__":
    sys.exit(main())
