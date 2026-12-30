"""人格漂移护栏验收（2026-10-27）。

## 这一批防什么

用户观察到："最开始什么人格，后续就很难改过来了，即便修改提示词。"
根因是**自证闭环**：助手自己的话被检索回来 → 当成"我一贯如此"的证据 → 更固化。
这一批把两道闸门钉住：

1. **检索降权**：助手原话 × `RETRIEVAL_ASSISTANT_WEIGHT`（默认 0.5）；
2. **风格卡降权**：被判定为"助手风格"的 L2 卡 × `RETRIEVAL_STYLE_CARD_WEIGHT`（0.6），
   判定由 `memory/persona_guard.py` 的确定性规则做（不依赖模型听话）；
3. **写卡约束**：提炼提示词里明令只写用户侧。

## 跑法

    python verify_persona_drift.py
"""

from __future__ import annotations

import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

_passed = 0
_failed = 0
_failures: list[str] = []

RESULT_MARKER = "SCML-VERIFY"

_INJECTIONS = {
    "assistant_weight_off": lambda: _inject_weight_off(),
    "style_card_not_flagged": lambda: _inject_no_flag(),
}


def _inject_weight_off() -> None:
    """助手原话不再降权 → 自证闭环回来。"""
    import config

    config.RETRIEVAL_ASSISTANT_WEIGHT = 1.0


def _inject_no_flag() -> None:
    """风格卡判定永远 False → 助手行为卡照常全权参与检索。"""
    from memory import persona_guard

    persona_guard.looks_like_assistant_style = lambda text: False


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
    import config
    from embedding import MockEmbedder
    from memory.retrieval import Retriever, score_memory, speaker_weight
    from store.log_store import LogStore

    # ------------------------------------------------------------ 1
    section("1. ★★ 助手原话在检索里被降权（用户优先）")
    check("★★ 用户的话不降权", speaker_weight({"type": "user_msg"}) == 1.0,
          str(speaker_weight({"type": "user_msg"})))
    check("★★ 助手的话按配置降权",
          speaker_weight({"type": "assistant_msg"}) == config.RETRIEVAL_ASSISTANT_WEIGHT,
          str(speaker_weight({"type": "assistant_msg"})))
    check("★ 别的类型（经验卡）不受影响", speaker_weight({"type": "summary"}) == 1.0)

    run_embedder = MockEmbedder()
    query = "我这条鱼脑子不牢靠"
    vector = run_embedder.embed(query)
    base = {"embedding": vector, "importance": 0.5,
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    user_detail = score_memory(vector, {**base, "type": "user_msg"})
    assist_detail = score_memory(vector, {**base, "type": "assistant_msg"})
    ratio = assist_detail["score"] / max(1e-9, user_detail["score"])
    check("★★ 完全相同的记录，助手那条分数是用户的 0.5 倍",
          abs(ratio - float(config.RETRIEVAL_ASSISTANT_WEIGHT)) < 1e-6,
          f"{ratio:.3f}")
    check("★★ 明细里能看出被降权了",
          assist_detail.get("speaker_weight") == float(config.RETRIEVAL_ASSISTANT_WEIGHT),
          str(assist_detail.get("speaker_weight")))
    check("★★ base_score 不动（置信/下钻的语义别被污染）",
          abs(user_detail["base_score"] - assist_detail["base_score"]) < 1e-6,
          f"{user_detail['base_score']:.4f} vs {assist_detail['base_score']:.4f}")

    # ------------------------------------------------------------ 2
    section("2. ★★ 实测：同一句话，用户说的版本排在助手版本前面")
    tmp = Path(tempfile.mkdtemp(prefix="scml_drift_"))
    store = LogStore(tmp / "log.db")
    now = datetime.now(timezone.utc)
    text = "我这条鱼脑子不牢靠"
    for index in range(2):
        store.add({
            "session_id": "s1", "content": text, "type": "assistant_msg",
            "timestamp": (now - timedelta(minutes=index)).isoformat(timespec="seconds"),
        })
    for index in range(2):
        store.add({
            "session_id": "s1", "content": text, "type": "user_msg",
            "timestamp": (now - timedelta(minutes=10 + index)).isoformat(
                timespec="seconds"),
        })
    hits = Retriever(log_store=store, embedder=MockEmbedder()).retrieve(text, top_k=4)
    kinds = [str(hit.get("type")) for hit in hits]
    check("★★ 排在前面的是用户说的那条", kinds and kinds[0] == "user_msg", str(kinds))

    # ------------------------------------------------------------ 3
    section("3. ★★ 风格卡判定（确定性规则，不靠模型听话）")
    from memory.persona_guard import flag_meta, looks_like_assistant_style

    for text_case in (
        "助手被调侃时顺着玩笑自嘲，把称呼接过来",
        "助手根据用户反馈当场调整回答方式和标点习惯",
        "说完我记着 我这条鱼脑子不牢靠",
    ):
        check(f"★★ 判为风格卡：{text_case[:14]}…",
              looks_like_assistant_style(text_case) is True)
    for text_case in (
        "用户在准备某公司那个申请，已经提交了材料",
        "用户说话软、用词细，被很多人说像女生",
    ):
        check(f"★ 用户侧的经验卡**不**误杀：{text_case[:14]}…",
              looks_like_assistant_style(text_case) is False)
    meta = flag_meta({}, "助手被调侃时顺着玩笑自嘲")
    check("★★ 命中后 meta 里有 assistant_style 标记",
          meta.get("assistant_style") is True, str(meta))

    # ------------------------------------------------------------ 4
    section("4. ★★ 风格卡在检索里降权（0.6 倍）")
    from memory.retrieval import _shape_condensed

    plain = _shape_condensed({"summary": "x", "score": 0.8,
                              "created_at": "2026-10-01T00:00:00"})
    styled = _shape_condensed({"summary": "x", "score": 0.8,
                               "created_at": "2026-10-01T00:00:00",
                               "meta": {"assistant_style": True}})
    check("★★ 风格卡分数被乘上权重",
          abs(styled["score"] - 0.8 * float(config.RETRIEVAL_STYLE_CARD_WEIGHT)) < 1e-6,
          f"{styled['score']:.3f}")
    check("★ 普通卡不受影响", abs(plain["score"] - 0.8) < 1e-9, str(plain["score"]))

    # ------------------------------------------------------------ 4b
    section("4b. ★★ 统一判定入口：L1 不误伤、来源过半也算")
    from memory.persona_guard import should_flag_card

    check("★★ L1 统计卡永远不打标记（它不是经验卡）",
          should_flag_card("l1_stat", "L1 现象（用户 38 / 助手 39）",
                           ["assistant_msg", "assistant_msg"]) is False)
    check("★★ 正文在写助手风格 → 打",
          should_flag_card("", "助手被调侃时顺着玩笑自嘲", ["user_msg"]) is True)
    check("★★ 正文没写“助手”、来源全是助手的话、且带风格词 → 也打",
          should_flag_card("", "被人拿体型开玩笑，顺着玩笑自嘲，把称呼接过来",
                           ["assistant_msg", "assistant_msg"]) is True)
    check("★★ 来源是助手但正文只是建议（无风格词）→ 不打（防误报）",
          should_flag_card("", "想早起但作息未定，先问清对方几点睡再倒推",
                           ["assistant_msg", "assistant_msg"]) is False)
    check("★ 来源全是用户的话 → 不打",
          should_flag_card("", "用户在准备申请材料", ["user_msg", "user_msg"]) is False)
    check("★ 一半对一半 → 不打（宁可漏，不可错杀）",
          should_flag_card("", "用户在准备申请材料",
                           ["assistant_msg", "user_msg"]) is False)

    # ------------------------------------------------------------ 5
    section("5. ★★ 写卡提示词里明令只写用户侧")
    from memory.card_extractor import SYSTEM_PROMPT

    check("★★ 提示词要求「只提炼关于人的经验」", "只提炼" in SYSTEM_PROMPT)
    check("★★ 提示词明确禁止写助手风格",
          "不要提炼助手自己" in SYSTEM_PROMPT, SYSTEM_PROMPT[-160:])
    check("★ 提示词要求改成用户侧表述",
          "用户对" in SYSTEM_PROMPT, SYSTEM_PROMPT[-160:])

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
