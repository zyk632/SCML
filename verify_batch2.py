"""批次 2 验收：记忆活起来（写入管线 + 加权检索）。

交付物（路线图批次 2）：
    手工塞几条记忆（新旧不同、importance 不同）→ 检索排序符合近因/重要性预期

⚠️ 这批有一个**必须说清的边界**：
    mock 嵌入用的是**哈希向量，和语义毫无关系**。
    它能验证：排序公式、字段完整性、管线连通性。
    它**不能**验证：语义相关性。
    所以下面凡是"语义"相关的断言，都是**用测试向量人工构造出已知相似度**来验公式，
    而不是"跑一下看看效果像不像"。真要验证语义必须切 api 后端。

直接跑：  python verify_batch2.py
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

# 机器可读结果行标记（纯 ASCII），供门禁解析；中文一旦进管道就可能变成 `�`
RESULT_MARKER = "SCML-VERIFY"

import config  # noqa: E402
from embedding import (
    blend_vectors,
    cosine_similarity,
    get_embedder,
    make_test_vector,
    zero_vector,
)
from memory.memory_stream import MemoryStream, RuleImportanceScorer
from memory.retrieval import Retriever, importance_score, recency_score, score_memory
from store.log_store import LogStore

TMP_DIR = Path(tempfile.gettempdir()) / "scml_batch2_check"

_passed = 0
_failed = 0
_failures: list[str] = []

# 固定基准时刻：所有时间断言都相对它算，保证任何一天跑结果都一样（可复现）
NOW = datetime(2026, 10, 14, 12, 0, 0, tzinfo=timezone.utc)

# 故障注入：只给 tools/gate_selfcheck_batch2.py 用（CODING_STANDARDS §六.6）。
# 注入的是**公式系数**，因为批次 2 这一批最容易悄悄写错的就是公式本身：
# 系数抄错、半衰期当成 λ 用、gamma 忘了开方 —— 这几种错都不会抛异常，
# 只会让排序慢慢变得不对，光看结果很难发现。
_INJECTIONS = {
    "w1": lambda: setattr(config, "RETRIEVAL_W1", 0.9),
    "w2": lambda: setattr(config, "RETRIEVAL_W2", 0.0),
    "w3": lambda: setattr(config, "RETRIEVAL_W3", 0.0),
    "gamma": lambda: setattr(config, "IMPORTANCE_GAMMA", 1.0),
    # 把半衰期当 λ 直接用的经典错误：λ=24 会让 24 小时前也衰减到约 0
    "lambda_vs_halflife": lambda: setattr(config, "RECENCY_HALFLIFE_H", 1.0 / 24.0),
    "llm_weight": lambda: (
        setattr(config, "IMPORTANCE_RULE_W", 1.0),
        setattr(config, "IMPORTANCE_LLM_W", 0.0),
    ),
}

_INJECTED = ""


def _apply_injection() -> str:
    """按环境变量 SCML_INJECT 注入一个错值。"""
    import os

    key = os.environ.get("SCML_INJECT", "").strip()
    if not key:
        return ""
    if key not in _INJECTIONS:
        raise SystemExit(f"未知的故障注入类型：{key}（可选 {sorted(_INJECTIONS)}）")
    _INJECTIONS[key]()
    return key


def check(label: str, condition: bool, detail: str = "") -> None:
    global _passed, _failed
    if condition:
        _passed += 1
        print(f"  [OK]   {label}")
    else:
        _failed += 1
        _failures.append(f"{label} {detail}".strip())
        print(f"  [FAIL] {label} {detail}".rstrip())


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def _reset() -> None:
    import time

    if TMP_DIR.exists():
        for _ in range(5):
            try:
                shutil.rmtree(TMP_DIR)
                break
            except PermissionError:
                time.sleep(0.3)
    TMP_DIR.mkdir(parents=True)


def hours_ago(hours: float) -> str:
    """相对 NOW 的 ISO 时间戳。"""
    return (NOW - timedelta(hours=hours)).isoformat(timespec="seconds")


def main() -> int:
    global _INJECTED
    _INJECTED = _apply_injection()
    if _INJECTED:
        print(f"（故障注入已生效：{_INJECTED} —— 本次理应报错）")

    _reset()

    # ------------------------------------------------------------ 1. 嵌入
    section("1. 嵌入封装（mock = 确定性哈希向量）")
    embedder = get_embedder("mock")
    v1 = embedder.embed("同一句话")
    v2 = embedder.embed("同一句话")
    v3 = embedder.embed("另一句话")

    check("返回的是向量", isinstance(v1, list) and len(v1) > 0, f"长度 {len(v1)}")
    check("同文本 → 同向量（确定性，且跨进程稳定）", v1 == v2)
    check("不同文本 → 不同向量", v1 != v3)
    check("已 L2 归一化（点积即余弦）",
          abs(sum(x * x for x in v1) - 1.0) < 1e-9,
          f"模长平方 {sum(x * x for x in v1)}")
    check("零向量不会让余弦崩掉", cosine_similarity([], v1) == 0.0)

    from embedding import NullEmbedder
    check("none 后端返回空向量", NullEmbedder().embed("x") == [])
    check("未知后端报错并列出可选项",
          _raises_value_error(lambda: get_embedder("no_such")))

    # ------------------------------------------------------------ 2. 两个分项
    section("2. 近因项与重要性项（公式逐条对）")

    # ⚠️ 先钉死规格默认值，再做公式检查。
    # 为什么这一步不能省：下面的公式断言如果写成
    #     recency_score(hours_ago(config.RECENCY_HALFLIFE_H)) == 0.5
    # 那就是**拿被测值算预期值**，半衰期被改错它照样通过 —— 典型的自指断言、假绿。
    # 这个自检第一版就是这么写的，被工具/门禁自检.py 抓出来了。
    check("规格默认值：w1/w2/w3 = 0.5/0.3/0.2",
          (config.RETRIEVAL_W1, config.RETRIEVAL_W2, config.RETRIEVAL_W3) == (0.5, 0.3, 0.2),
          f"实际 {config.RETRIEVAL_W1}/{config.RETRIEVAL_W2}/{config.RETRIEVAL_W3}")
    check("规格默认值：近因半衰期 = 24 小时",
          config.RECENCY_HALFLIFE_H == 24.0, f"实际 {config.RECENCY_HALFLIFE_H}")
    check("规格默认值：重要性 gamma = 2",
          config.IMPORTANCE_GAMMA == 2.0, f"实际 {config.IMPORTANCE_GAMMA}")
    check("规格默认值：双通道权重 = 0.6 / 0.4",
          (config.IMPORTANCE_RULE_W, config.IMPORTANCE_LLM_W) == (0.6, 0.4),
          f"实际 {config.IMPORTANCE_RULE_W}/{config.IMPORTANCE_LLM_W}")

    h = 24.0  # 写死规格值，不用 config.RECENCY_HALFLIFE_H（见上面的说明）
    check(f"0 小时前 = 1.0", abs(recency_score(hours_ago(0), now=NOW) - 1.0) < 1e-9)
    check(f"{h} 小时前 = 0.5（半衰期定义，用规格值 24 验）",
          abs(recency_score(hours_ago(h), now=NOW) - 0.5) < 1e-9,
          f"实际 {recency_score(hours_ago(h), now=NOW)}")
    check("2 个半衰期前 = 0.25",
          abs(recency_score(hours_ago(2 * h), now=NOW) - 0.25) < 1e-9,
          f"实际 {recency_score(hours_ago(2 * h), now=NOW)}")
    check("半衰期真的被当半衰期用（不是把 24 当 λ）",
          recency_score(hours_ago(24), now=NOW) > 0.4,
          "如果把半衰期当 λ 用，24 小时前会衰减到接近 0")
    check("时间戳解析不出来 → 0.0（不崩）", recency_score("不是时间", now=NOW) == 0.0)
    check("时间戳为空 → 0.0", recency_score(None, now=NOW) == 0.0)
    check("未来时间被夹到 1.0（时钟漂移不放大分数）",
          recency_score(hours_ago(-5), now=NOW) == 1.0)

    check("importance 用 gamma=2：f(0.5)=0.25",
          abs(importance_score(0.5) - 0.25) < 1e-9)
    check("f(1.0)=1.0", abs(importance_score(1.0) - 1.0) < 1e-9)
    check("gamma 确实在放大差异（0.8 与 0.4 的差距被拉开）",
          importance_score(0.8) - importance_score(0.4) > (0.8 - 0.4))
    check("脏数据被夹住（5 和 -1 不会产生离谱分）",
          importance_score(5) == 1.0 and importance_score(-1) == 0.0)

    # 总分公式：手算一遍和实现比
    q = make_test_vector("q")
    mem = {"embedding": list(q), "timestamp": hours_ago(0), "importance": 1.0}
    detail = score_memory(q, mem, now=NOW)
    expected = config.RETRIEVAL_W1 * 1.0 + config.RETRIEVAL_W2 * 1.0 + config.RETRIEVAL_W3 * 1.0
    check("总分 = w1·cos + w2·近因 + w3·重要性（手算核对）",
          abs(detail["score"] - expected) < 1e-9,
          f"实现 {detail['score']} vs 手算 {expected}")
    check("三项权重加起来是 1.0（0.5+0.3+0.2）",
          abs(config.RETRIEVAL_W1 + config.RETRIEVAL_W2 + config.RETRIEVAL_W3 - 1.0) < 1e-9)

    # 没有向量的记录：不崩，相关项记 0
    no_vec = score_memory(q, {"embedding": [], "timestamp": hours_ago(0), "importance": 1.0},
                          now=NOW)
    check("没向量的记录相关项记 0、其它项照常",
          no_vec["relevance"] == 0.0 and no_vec["recency"] == 1.0)

    # ------------------------------------------------------------ 3. 写入管线
    section("3. 写入管线（MemoryStream）")
    store = LogStore(TMP_DIR / "store.db")
    stream = MemoryStream(log_store=store, embedder=embedder)

    uid = stream.write("我今天决定了，以后每天早上七点起来背单词",
                       "user_msg", session_id="A", timestamp=hours_ago(0))
    record = store.get(uid)
    check("写入成功且能读回", record is not None and record["session_id"] == "A")
    check("自动带了 embedding",
          record is not None and len(record["embedding"]) == len(v1))
    check("importance 落在 [0,1]", record is not None and 0.0 <= record["importance"] <= 1.0,
          f"实际 {record['importance'] if record else None}")

    meta = (record or {}).get("meta") or {}
    check("meta 里记了分数来源（可复核）",
          meta.get("importance_source") == "rule_only", f"实际 {meta.get('importance_source')}")
    check("meta 里记了两个通道各自的原始分",
          "importance_rule" in meta and "importance_llm" in meta)
    check("meta 里记了规则信号明细", isinstance(meta.get("rule_signals"), dict))
    check("meta 里记了嵌入后端名（防止拿 mock 结果当效果证据）",
          meta.get("embedder") == "mock", f"实际 {meta.get('embedder')}")

    # 双通道：没有 LLM 通道时不假装是 0.6/0.4 融合
    check("没有 LLM 通道时，分数就是规则分（不假装融合）",
          abs(record["importance"] - meta["importance_rule"]) < 1e-12
          and meta["importance_llm"] is None)

    # 有 LLM 通道时，严格按 0.6/0.4 融合
    class FakeLlmScorer:
        name = "fake"

        def score(self, content: str, mem_type: str) -> float:
            return 1.0

    stream2 = MemoryStream(log_store=store, embedder=embedder, llm_scorer=FakeLlmScorer())
    uid2 = stream2.write("随便一句话", "user_msg", session_id="A", timestamp=hours_ago(0))
    rec2 = store.get(uid2)
    meta2 = rec2["meta"]
    # 预期值写死 0.6/0.4（规格值），不用 config.IMPORTANCE_*_W ——
    # 否则权重被改成单通道时，这条断言会自己跟着改，永远通过。
    expected_blend = 0.6 * meta2["importance_rule"] + 0.4 * 1.0
    check("有 LLM 通道时按 0.6/0.4 严格融合（用规格值算，不信配置）",
          abs(meta2["importance_llm"] - 1.0) < 1e-12
          and abs(rec2["importance"] - expected_blend) < 1e-9,
          f"实现 {rec2['importance']} vs 手算 {expected_blend}")
    check("融合后来源标成 dual_channel", meta2["importance_source"] == "dual_channel")

    # 显式传 importance 时不覆盖
    uid3 = stream.write("这条我自己定分", "user_msg", session_id="A",
                        importance=0.77, timestamp=hours_ago(0))
    check("显式传入的 importance 不被覆盖", abs(store.get(uid3)["importance"] - 0.77) < 1e-12)

    # 规则通道的偏置：助手消息比用户消息低
    scorer = RuleImportanceScorer()
    user_score = scorer.score("我今天决定了，以后每天早上七点起来背单词", "user_msg")
    assistant_score = scorer.score("我今天决定了，以后每天早上七点起来背单词", "assistant_msg")
    check("助手消息默认降权（用户的话才是'他说的'）", assistant_score < user_score)

    # 会话区分
    stream.write("会话B的内容", "user_msg", session_id="B", timestamp=hours_ago(1))
    check("两个会话分得开",
          len(store.query_by_session("A", 99)) == 3 and len(store.query_by_session("B", 99)) == 1)

    # ------------------------------------------------------------ 4. 检索排序
    section("4. 加权检索排序（这批的重点）")
    # 另起一个干净的库，构造已知相似度的场景
    store2 = LogStore(TMP_DIR / "rank.db")
    stream_b = MemoryStream(log_store=store2, embedder=embedder)

    base = make_test_vector("目标主题")
    other = make_test_vector("完全不同的主题")
    query_vec = list(base)

    # 三条记录：相关度各不相同，近因与重要性**都相同**，用来单独验相关度
    ids = {}
    for name, weight in (("很相关", 0.9), ("有点相关", 0.4), ("不相关", 0.0)):
        vec = blend_vectors(base, other, 1.0 - weight)
        ids[name] = store2.add({
            "content": name, "type": "user_msg", "session_id": "R",
            "timestamp": hours_ago(1), "importance": 0.5, "embedding": vec,
        })

    retriever = Retriever(log_store=store2, embedder=_FixedEmbedder(query_vec))
    hits = retriever.retrieve("随便", top_k=5, now=NOW)
    order = [h["content"] for h in hits]
    check("相关度高的排前面", order == ["很相关", "有点相关", "不相关"], f"实际顺序 {order}")

    # 人工核对自己的相似度构造是不是真的单调（不然上面那条断言可能只是巧合）
    sims = [cosine_similarity(query_vec, store2.get(ids[n])["embedding"])
            for n in ("很相关", "有点相关", "不相关")]
    check("构造的相似度确实单调递减（先证明测试数据是对的）",
          sims[0] > sims[1] > sims[2], f"实际相似度 {[round(s, 4) for s in sims]}")

    # 近因：相关度与重要性相同，只差时间。
    # 这里用全零向量把"相关度"这一项干净地归零，否则手算核对会多出一项随机干扰。
    store3 = LogStore(TMP_DIR / "recency.db")
    zero_vec = zero_vector()
    query_zeros = _FixedEmbedder(list(zero_vec))
    old_id = store3.add({"content": "旧", "type": "user_msg", "session_id": "R",
                         "timestamp": hours_ago(36), "importance": 0.5, "embedding": zero_vec})
    new_id = store3.add({"content": "新", "type": "user_msg", "session_id": "R",
                         "timestamp": hours_ago(0), "importance": 0.5, "embedding": zero_vec})
    r3 = Retriever(log_store=store3, embedder=query_zeros)
    hits3 = r3.retrieve("随便", top_k=5, now=NOW)
    check("相关度与重要性相同时，新的排在旧的前面",
          [h["content"] for h in hits3] == ["新", "旧"],
          f"实际 {[h['content'] for h in hits3]}")
    gap = hits3[0]["score"] - hits3[1]["score"]
    expected_gap = config.RETRIEVAL_W2 * (1.0 - recency_score(hours_ago(36), now=NOW))
    check("新旧分差 = w2·(1 - 旧记录的近因项)（手算核对）",
          abs(gap - expected_gap) < 1e-9, f"实现 {gap} vs 手算 {expected_gap}")

    # 重要性：相关度与时间相同，只差 importance
    store4 = LogStore(TMP_DIR / "importance.db")
    store4.add({"content": "低重要", "type": "user_msg", "session_id": "R",
                "timestamp": hours_ago(0), "importance": 0.2, "embedding": zero_vec})
    store4.add({"content": "高重要", "type": "user_msg", "session_id": "R",
                "timestamp": hours_ago(0), "importance": 0.9, "embedding": zero_vec})
    r4 = Retriever(log_store=store4, embedder=query_zeros)
    hits4 = r4.retrieve("随便", top_k=5, now=NOW)
    check("相关度与时间相同时，importance 高的排前面",
          [h["content"] for h in hits4] == ["高重要", "低重要"],
          f"实际 {[h['content'] for h in hits4]}")
    gap4 = hits4[0]["score"] - hits4[1]["score"]
    expected_gap4 = config.RETRIEVAL_W3 * (0.9 ** config.IMPORTANCE_GAMMA - 0.2 ** config.IMPORTANCE_GAMMA)
    check("重要性分差 = w3·(0.9² - 0.2²)（手算核对）",
          abs(gap4 - expected_gap4) < 1e-9, f"实现 {gap4} vs 手算 {expected_gap4}")

    # 三层对抗：新但低重要 vs 旧但高重要 —— 验证权重真的是 0.5/0.3/0.2 而不是随便排的
    store5 = LogStore(TMP_DIR / "conflict.db")
    store5.add({"content": "新-低重要", "type": "user_msg", "session_id": "R",
                "timestamp": hours_ago(0), "importance": 0.1, "embedding": zero_vec})
    store5.add({"content": "旧-高重要", "type": "user_msg", "session_id": "R",
                "timestamp": hours_ago(36), "importance": 0.95, "embedding": zero_vec})
    r5 = Retriever(log_store=store5, embedder=query_zeros)
    hits5 = r5.retrieve("随便", top_k=5, now=NOW)
    expected_winner = "旧-高重要" if (
        config.RETRIEVAL_W2 * recency_score(hours_ago(36), now=NOW)
        + config.RETRIEVAL_W3 * 0.95 ** 2
        > config.RETRIEVAL_W2 * 1.0 + config.RETRIEVAL_W3 * 0.1 ** 2
    ) else "新-低重要"
    check(f"权重对抗场景：按公式算应该是「{expected_winner}」赢",
          hits5[0]["content"] == expected_winner,
          f"实际赢的是 {hits5[0]['content']}")

    # 归档记录默认不参与
    store6 = LogStore(TMP_DIR / "archive.db")
    keep_id = store6.add({"content": "保留", "type": "user_msg", "session_id": "R",
                          "timestamp": hours_ago(0), "importance": 0.5, "embedding": zero_vec})
    arch_id = store6.add({"content": "归档", "type": "user_msg", "session_id": "R",
                          "timestamp": hours_ago(0), "importance": 0.9, "embedding": zero_vec})
    store6.mark_archived([arch_id])
    r6 = Retriever(log_store=store6, embedder=query_zeros)
    default_hits = r6.retrieve("随便", top_k=5, now=NOW)
    check("归档记录默认不参与检索",
          [h["content"] for h in default_hits] == ["保留"],
          f"实际 {[h['content'] for h in default_hits]}")
    with_arch = r6.retrieve("随便", top_k=5, now=NOW, include_archived=True)
    check("显式要求时可以包含归档记录", len(with_arch) == 2)
    check("切换检索范围不破坏数据（归档记录还在库里）", store6.count() == 2)

    # 结果字段
    check("结果带 score 与 layer 字段（§6 要求）",
          all("score" in h and h["layer"] == "log" for h in default_hits))
    check("结果带三个分项（排查排序问题要用）",
          all({"relevance", "recency", "importance"} <= set(h) for h in default_hits))
    check("top_k 生效", len(Retriever(log_store=store2, embedder=_FixedEmbedder(query_vec))
                            .retrieve("随便", top_k=2, now=NOW)) == 2)
    check("空库检索返回空列表，不报错",
          Retriever(log_store=LogStore(TMP_DIR / "empty.db"), embedder=embedder)
          .retrieve("随便", top_k=5) == [])

    # 分数表能打出来（人看的证据）
    section("5. 检索分数表（这就是给你看的证据）")
    print("  查询向量：与「目标主题」一致的固定向量")
    print("  三条记录的时间与重要性都相同，只有相关度不同")
    for line in retriever.score_table("随便", top_k=3).splitlines():
        print(line)

    # ------------------------------------------------------------ 汇总
    print(f"\n{'=' * 46}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("\n失败明细：")
        for item in _failures:
            print(f"  - {item}")
    print(f"{RESULT_MARKER} passed={_passed} failed={_failed}")
    return 1 if _failed else 0


class _FixedEmbedder:
    """测试替身：无论查什么，都返回同一个固定向量。

    为什么需要它 —— 上面几个断言要验的是"给定相关度相同，近因/重要性会不会
    正确改变排序"。如果让 mock 的哈希向量去算查询向量，各条记录与查询的相似度
    是随机噪声，那一项就成了干扰变量，断言就测不出东西了。
    """

    name = "fixed"

    def __init__(self, vector: list[float]) -> None:
        self.vector = list(vector)
        self.dim = len(vector)

    def embed(self, text: str) -> list[float]:
        return list(self.vector)

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [list(self.vector) for _ in texts]


def _raises_value_error(fn) -> bool:
    try:
        fn()
    except ValueError:
        return True
    except Exception:
        return False
    return False


if __name__ == "__main__":
    sys.exit(main())
