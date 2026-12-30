"""共享基类记忆验收：Java 式“默认继承公用，私有再封装”（2026-10-23）。

## 规则

- 共享库：所有用户只读继承；
- 私有库：每个用户/群单独，私有优先（覆盖共享）；
- **共享库不自动写入用户对话**（防止把甲的私事给乙看）。

## 跑法

    python verify_shared_memory.py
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
    "shared_not_merged": lambda: _inject_shared_not_merged(),
    "shared_beats_private": lambda: _inject_shared_beats_private(),
}


def _inject_shared_not_merged() -> None:
    from memory.retrieval import Retriever

    original = Retriever.__init__

    def patched(self, *args, **kwargs):
        kwargs["shared_condensed_store"] = None
        return original(self, *args, **kwargs)

    Retriever.__init__ = patched


def _inject_shared_beats_private() -> None:
    import config

    config.SHARED_MEMORY_WEIGHT = 1.5


def main() -> int:
    import config
    from embedding import MockEmbedder
    from memory.retrieval import Retriever
    from store.condensed_store import CondensedStore, DOMAIN_L1_STAT
    from store.log_store import LogStore

    tmp = Path(tempfile.mkdtemp(prefix="scml_shared_"))
    shared = CondensedStore(tmp / "shared.db")
    embedder = MockEmbedder()
    topic = "共同话题"
    vector = list(embedder.embed(topic))

    section("1. 共享库：所有人可见")
    shared_id = shared.add(
        "公共经验：先给结论，再解释。", vector, [],
        type="summary", domain="study", importance=0.6,
    )
    shared.add(
        "L1 统计：不该被共享检索命中", vector, [],
        type="summary", domain=DOMAIN_L1_STAT, importance=0.3,
    )
    check("共享库有 2 条", shared.count() == 2, str(shared.count()))

    section("2. 私有库：只对自己可见，且优先于共享")
    a_db = tmp / "a.db"
    a_log = LogStore(a_db)
    a_cond = CondensedStore(a_db)
    b_db = tmp / "b.db"
    b_log = LogStore(b_db)
    b_cond = CondensedStore(b_db)
    a_cond.add(
        "甲用户私有：他喜欢先看例子。", vector, [],
        type="summary", domain="study", importance=0.7,
    )
    b_cond.add(
        "乙用户私有：她喜欢先看结论。", vector, [],
        type="summary", domain="study", importance=0.7,
    )

    a_retriever = Retriever(
        log_store=a_log, embedder=embedder,
        condensed_store=a_cond, shared_condensed_store=shared,
    )
    b_retriever = Retriever(
        log_store=b_log, embedder=embedder,
        condensed_store=b_cond, shared_condensed_store=shared,
    )
    a_hits = a_retriever.retrieve_layered(topic, top_k=5)["hits"]
    b_hits = b_retriever.retrieve_layered(topic, top_k=5)["hits"]
    a_summaries = [str(h.get("summary") or "") for h in a_hits]
    b_summaries = [str(h.get("summary") or "") for h in b_hits]
    check("★★ 甲能看到共享记忆",
          any("公共经验" in s for s in a_summaries), str(a_summaries))
    check("★★ 甲能看到自己的私有记忆",
          any("甲用户私有" in s for s in a_summaries), str(a_summaries))
    check("★★ 甲看不到乙的私有记忆",
          all("乙用户私有" not in s for s in a_summaries), str(a_summaries))
    check("★★ 乙能看到共享记忆",
          any("公共经验" in s for s in b_summaries), str(b_summaries))
    check("★★ 乙看不到甲的私有记忆",
          all("甲用户私有" not in s for s in b_summaries), str(b_summaries))
    check("★ 私有排在共享前面（子类覆盖）",
          a_summaries and "甲用户私有" in a_summaries[0],
          str(a_summaries))
    check("★ 共享命中带 scope=shared",
          any(h.get("scope") == "shared" for h in a_hits),
          str([(h.get("summary"), h.get("scope")) for h in a_hits]))
    check("★ L1 统计不混进共享检索",
          all("L1 统计" not in s for s in a_summaries), str(a_summaries))
    shared_hit = next(h for h in a_hits if h.get("scope") == "shared")
    check("★★ 共享引用带 shared: 前缀",
          str(shared_hit.get("id", "")).startswith("shared:")
          and shared_hit.get("memory_id") == shared_id,
          str(shared_hit.get("id")))
    check("★★ 共享 usage 走共享 store",
          shared.touch_usage(shared_id) is not None
          and int(shared.get(shared_id).get("usage_count") or 0) >= 1,
          str(shared.get(shared_id).get("usage_count")))
    try:
        trace = a_retriever.provenance_trace(shared_hit)
        trace_ok = isinstance(trace, dict)
    except Exception as exc:  # noqa: BLE001
        trace_ok = False
        trace = f"{type(exc).__name__}: {exc}"
    check("★ 共享命中溯源不崩（无 L0 时如实返回）", trace_ok, str(trace))

    section("3. 共享库不会被私有写入污染")
    before = shared.count()
    a_cond.add("甲的另一个私事", vector, [], type="summary", domain="study")
    check("★★ 写私有不会改共享库", shared.count() == before,
          f"{before} -> {shared.count()}")
    check("★ 共享库没有甲的私事",
          all("甲的另一个私事" not in str(r.get("summary") or "")
              for r in shared.list_all()))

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
