"""BM25 关键词路验收（用户那张图的第 ③ 级：向量 + BM25 并行召回）。

为什么要这一路（本机实测，见 `检索索引实测.md`）：
    本地小模型对中文的分数被压得很扁 —— 任何两句中文的余弦都在 0.3–0.5，
    阈值 0.6 一个都切不掉，"同领域"和"同原理"几乎一样高。
    **向量在"字面精确匹配"上基本无能**，而 BM25 恰好补这个短板。

设计原则 7（确定性优先）：BM25 是确定性算法，**零 LLM、零成本**。

直接跑：  python verify_bm25.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

RESULT_MARKER = "SCML-VERIFY"

# 故障注入：只给 tools/gate_selfcheck_bm25.py 用（CODING_STANDARDS §六.6）。
_INJECTIONS = {
    "negative_idf": lambda: _inject_negative_idf(),
    "no_saturation": lambda: _inject_no_saturation(),
    "no_length_norm": lambda: _inject_no_length_norm(),
    "no_normalize_blend": lambda: _inject_no_normalize_blend(),
    "keyword_not_wired": lambda: _inject_keyword_not_wired(),
}


def _inject_keyword_not_wired() -> None:
    """把关键词路的权重调成 0 —— 等价于"没接线"，回到纯向量检索。

    这条注入防的是**接缝**：算法算得再对，只要回答路径没调它，就是死代码。
    """
    import config as _config

    _config.RETRIEVAL_KEYWORD_WEIGHT = 0.0


def _inject_negative_idf() -> None:
    """IDF 改成经典写法（不恒正）—— 高频词会给负分。"""
    import math

    import memory.bm25 as bm

    def patched(self, term):
        n = self.size
        if n == 0:
            return 0.0
        df = self._doc_freq.get(term, 0)
        if df == 0:
            return 0.0
        return math.log((n - df + 0.5) / (df + 0.5))  # ← 经典写法：df > N/2 时为负

    bm.BM25Index.idf = patched


def _inject_no_saturation() -> None:
    """去掉词频饱和：分数与词频成正比。"""
    import memory.bm25 as bm

    original = bm.BM25Index.score

    def patched(self, query, doc_id):
        if doc_id not in self._doc_len:
            return 0.0
        tokens = bm.tokenize(query)
        total = 0.0
        for term in set(tokens):
            freq = self._postings.get(term, {}).get(doc_id, 0)
            if freq:
                total += self.idf(term) * freq  # ← 线性累加，不饱和
        return total

    bm.BM25Index.score = patched


def _inject_no_length_norm() -> None:
    """丢掉长度归一（b=0）。"""
    import memory.bm25 as bm

    original = bm.BM25Index.score

    def patched(self, query, doc_id):
        if doc_id not in self._doc_len:
            return 0.0
        tokens = bm.tokenize(query)
        doc_len = self._doc_len[doc_id]
        avg_len = (self._total_len / self.size) if self.size else 0.0
        if avg_len <= 0:
            return 0.0
        total = 0.0
        for term in set(tokens):
            freq = self._postings.get(term, {}).get(doc_id, 0)
            if not freq:
                continue
            idf = self.idf(term)
            if idf <= 0:
                continue
            # ← b=0：彻底不做长度归一
            denom = freq + self.k1 * (1 - 0.0 + 0.0 * doc_len / avg_len)
            total += idf * (freq * (self.k1 + 1)) / denom if denom else 0.0
        return total

    bm.BM25Index.score = patched


def _inject_no_normalize_blend() -> None:
    """融合前不归一 —— BM25（无上界）会单方面压倒余弦（0~1）。"""
    import memory.bm25 as bm

    def patched(vector_scores, keyword_scores, *, weight=0.5):
        ids = set(vector_scores) | set(keyword_scores)
        return {
            doc_id: weight * vector_scores.get(doc_id, 0.0)
            + (1 - weight) * keyword_scores.get(doc_id, 0.0)   # ← 直接相加
            for doc_id in ids
        }

    bm.blend_scores = patched


def _apply_injection() -> str:
    import os

    key = os.environ.get("SCML_INJECT", "").strip()
    if not key:
        return ""
    if key not in _INJECTIONS:
        raise SystemExit(f"未知的故障注入类型：{key}（可选 {sorted(_INJECTIONS)}）")
    _INJECTIONS[key]()
    return key


# 必须在模块导入时生效（后续 from-import 会把对象绑走）
_INJECTED = _apply_injection()
if _INJECTED:
    print(f"（故障注入已生效：{_INJECTED} —— 本次理应报错）")

_passed = 0
_failed = 0
_failures: list[str] = []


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


def main() -> int:
    from memory.bm25 import BM25Index, blend_scores, tokenize

    # ------------------------------------------------------------ 1. 分词
    section("1. 分词（中文 2-gram + 英文整词）")

    toks = tokenize("微分方程")
    check("中文切 2-gram", toks == ["微分", "分方", "方程"], f"实际 {toks}")
    check("单字也能切（不会丢）", tokenize("和") == ["和"])
    check("两字词切出一个 gram", tokenize("概率") == ["概率"])
    check("英文按整词且小写化", "bm25" in tokenize("BM25 算法"), f"实际 {tokenize('BM25 算法')}")
    check("代码标识符不被切开",
          "get_embedding_dimension" in tokenize("调用 get_embedding_dimension 看看"),
          f"实际 {tokenize('调用 get_embedding_dimension 看看')}")
    check("数字保留", "408" in tokenize("考试 408 数学"))
    check("空串返回空列表", tokenize("") == [])
    check("标点被忽略", all(t.strip() for t in tokenize("你好，世界！")))

    # ------------------------------------------------------------ 2. 倒排与基本行为
    section("2. 倒排索引的基本行为")

    docs = {
        "d1": "微分方程直接解解不出来 通过换元变成标准方程再解",
        "d2": "某门课里的条件概率和贝叶斯公式",
        "d3": "今天中午吃了红烧肉",
        "d4": "线性代数的特征值和二次型",
        "d5": "微分方程和某门课都是考试数学的重点",
    }
    idx = BM25Index()
    for doc_id, text in docs.items():
        idx.add(doc_id, text)
    check("索引了 5 篇", idx.size == 5, f"实际 {idx.size}")

    hits = idx.search("微分方程", top_k=5)
    ids = [d for d, _ in hits]
    check("查询「微分方程」命中含该词的文档", set(ids) == {"d1", "d5"}, f"实际 {ids}")
    check("不含该词的文档不出现（精确匹配能力）",
          "d2" not in ids and "d3" not in ids and "d4" not in ids,
          "这正是向量做不到的：向量会给所有文档 0.3+ 的分")
    # 三字词其实能查到 —— 它切出的两个 gram 都在同一条里。
    # （我第一次断言"查不到"，错了：2-gram 比我以为的更有韧性。）
    check("三字词能查到（切出的多个 gram 都在同一条里）",
          [d for d, _ in idx.search("贝叶斯", top_k=5)] == ["d2"],
          f"实际 {idx.search('贝叶斯', top_k=5)}")
    check("跨 gram 边界的词也能查（只要 gram 命中）",
          [d for d, _ in idx.search("斯公式", top_k=5)] == ["d2"],
          f"实际 {idx.search('斯公式', top_k=5)}")
    # 碎片 gram 的权重靠 IDF 压低 —— 但这需要**足够的文档量**才看得出来。
    # 第一版我在 5 篇的小库上断言"碎片 IDF < 实词 IDF"，错了：
    # 两者都只出现在 1 篇里，df 相同 → IDF 必然相同。
    # 这里补几篇含碎片的文档，才谈得上验证 IDF 的作用。
    bigger = BM25Index()
    bigger.add_all([{"id": f"x{i}", "content": f"的条 {i}"} for i in range(5)])
    bigger.add("real", "公式")
    check("碎片 gram 的 IDF 会被压低（文档量足够时）",
          bigger.idf("的条") < bigger.idf("公式"),
          f"碎片「的条」（5 篇）={bigger.idf('的条'):.3f}  "
          f"实词「公式」（1 篇）={bigger.idf('公式'):.3f}")
    check("小库上 IDF 区分不出碎片与实词（这是 IDF 的样本量限制，不是 bug）",
          idx.idf("的条") == idx.idf("公式"),
          "5 篇文档里两者 df 都是 1，所以 IDF 相同 —— 记录这个事实，别以为是实现错了")
    check("分数为正", all(s > 0 for _, s in hits))
    check("按分数降序", all(hits[i][1] >= hits[i + 1][1] for i in range(len(hits) - 1)))

    # 这就是"向量无能、BM25 能干"的那件事
    vec_like = idx.search("今天中午吃了红烧肉", top_k=5)
    check("查询与某文档完全一致时它排第一", vec_like[0][0] == "d3",
          f"实际 {[d for d, _ in vec_like]}")
    check("查询词一个都不在库里 → 返回空（不是给一堆低分）",
          idx.search("量子纠缠退相干", top_k=5) == [],
          "向量在这里会给全部文档 0.3+ 的分，掩盖'其实没有'这个事实")

    # ------------------------------------------------------------ 3. IDF 与词频饱和
    section("3. IDF 与词频饱和（BM25 的核心性质）")

    # ⚠️ 这里第一版我用了 "贝叶斯" 这个词，结果 IDF=0 ——
    #    因为库里那条是 "贝叶斯公式"，切出来是 贝叶/叶斯/斯公/公式，**没有 "贝叶斯" 这个 token**。
    #    选测试词必须用**真实存在的 gram**。
    check("高频词 IDF 低、低频词 IDF 高",
          idx.idf("微分") < idx.idf("公式"),
          f"微分={idx.idf('微分'):.3f}（出现在 2 篇） "
          f"公式={idx.idf('公式'):.3f}（只出现在 1 篇）")
    check("未登录的整词 IDF = 0（但它切出的 gram 可能有 IDF）",
          idx.idf("贝叶斯") == 0.0 and idx.idf("贝叶") > 0.0,
          "这正是 2-gram 的工作方式：匹配的是 gram，不是词")
    check("不存在的词 IDF = 0", idx.idf("不存在词") == 0.0)
    check("IDF 恒非负（避开经典写法的负 IDF 坑）",
          all(idx.idf(t) >= 0 for t in ["微分", "的", "方程", "考试"]),
          "负数 IDF 会导致'出现这个词反而扣分'")

    # 词频饱和：一条里塞 20 次，分数不该涨 20 倍
    sat = BM25Index()
    sat.add("a", "微分方程")
    sat.add("b", " ".join(["微分方程"] * 20))
    score_a = sat.score("微分方程", "a")
    score_b = sat.score("微分方程", "b")
    check("词频饱和生效（重复 20 次不会拿 20 倍分）",
          score_b < score_a * 20, f"1 次={score_a:.3f}，20 次={score_b:.3f}")
    check("但重复确实提高分数（不是无视词频）", score_b > score_a)

    # 长度归一：长文档里的命中要打折
    norm = BM25Index()
    norm.add("short", "微分方程")
    norm.add("long", "微分方程 加上 一大堆 和 这个 词 完全 无关 的 内容 用来 把 长度 拉长")
    check("长度归一生效（长文档里的命中分更低）",
          norm.score("微分方程", "short") > norm.score("微分方程", "long"),
          f"短={norm.score('微分方程', 'short'):.3f} "
          f"长={norm.score('微分方程', 'long'):.3f}")

    # ------------------------------------------------------------ 4. 幂等与维护
    section("4. 幂等与索引维护")

    again = BM25Index()
    again.add("x", "微分方程")
    again.add("x", "微分方程")   # 重复加同一个 id
    check("重复加同一个 id 不重复计数（幂等）", again.size == 1)

    again.add("x", "换了内容：某门课")
    check("重复加同一个 id 会替换内容",
          again.search("某门课", top_k=1)[0][0] == "x" and again.size == 1)
    check("替换后旧词不再命中该文档", again.search("微分方程", top_k=5) == [])

    again.remove("x")
    check("remove 之后 size 归零", again.size == 0)
    again.remove("x")
    check("remove 不存在的 id 不报错（幂等）", again.size == 0)

    empty = BM25Index()
    check("空索引查询返回空（不崩）", empty.search("任意", top_k=5) == [])
    check("空索引 IDF 为 0（不除零）", empty.idf("任意") == 0.0)

    blank = BM25Index()
    blank.add("b", "")
    check("空文档不崩", blank.size == 1)
    check("空文档查询不到它", blank.search("任意", top_k=5) == [])

    # 批量建索引
    batch = BM25Index()
    n = batch.add_all([{"id": k, "content": v} for k, v in docs.items()])
    check("add_all 批量建索引", n == 5 and batch.size == 5)

    # ------------------------------------------------------------ 5. 两路融合
    section("5. 两路融合（用户那张图第 ③ 级：向量 + BM25）")

    # 模拟：向量路和关键词路的原始分（量纲完全不同，这正是要归一的原因）
    vec = {"a": 0.62, "b": 0.58, "c": 0.71}
    key = {"a": 9.3, "b": 0.0, "d": 4.1}

    blended = blend_scores(vec, key, weight=0.5)
    check("融合覆盖两路的全部文档（不丢任何一路的命中）",
          set(blended) == {"a", "b", "c", "d"}, f"实际 {set(blended)}")
    check("只在关键词路出现的文档不被丢掉（d）", "d" in blended)
    check("只在向量路出现的文档不被丢掉（c）", "c" in blended)
    check("融合分数在 [0,1] 内（两路都归一到本路最高分）",
          all(0.0 <= v <= 1.0 for v in blended.values()),
          f"实际 {blended}")

    # weight 的语义：调高更像向量路
    v_heavy = blend_scores(vec, key, weight=1.0)
    k_heavy = blend_scores(vec, key, weight=0.0)
    check("weight=1.0 → 结果等于归一后的向量路",
          abs(v_heavy["c"] - 1.0) < 1e-9 and abs(v_heavy["d"] - 0.0) < 1e-9,
          f"实际 {v_heavy}")
    check("weight=0.0 → 结果等于归一后的关键词路",
          abs(k_heavy["a"] - 1.0) < 1e-9 and abs(k_heavy["c"] - 0.0) < 1e-9,
          f"实际 {k_heavy}")
    check("两路都命中时分数更高（互补生效）",
          blended["a"] > blended["b"] and blended["a"] > blended["d"],
          f"a={blended['a']:.3f} b={blended['b']:.3f} d={blended['d']:.3f}")

    check("任一路为空时不崩",
          blend_scores({}, key, weight=0.5) == {"a": 0.5, "b": 0.0, "d": 0.5}
          or set(blend_scores({}, key)) == {"a", "b", "d"})
    check("两路都空返回空", blend_scores({}, {}) == {})
    check("全零分数不除零", blend_scores({"a": 0.0}, {"a": 0.0}) == {"a": 0.0})

    # ------------------------------------------------------------ 6. 真实场景：为什么需要它
    section("6. 真实场景：BM25 补上了向量补不上的那一块")

    real = BM25Index()
    real.add_all([
        {"id": "m1", "content": "微分方程直接解解不出来 通过换元变成标准方程再解"},
        {"id": "m2", "content": "某门课里条件概率和贝叶斯公式总是搞混"},
        {"id": "m3", "content": "我叫示例用户 正在准备考试"},
        {"id": "m4", "content": "get_embedding_dimension 这个方法改名了"},
    ])
    code_hits = real.search("get_embedding_dimension", top_k=5)
    check("代码标识符能精确命中（向量路在这里会糊成一片）",
          len(code_hits) == 1 and code_hits[0][0] == "m4",
          f"实际 {code_hits}")
    check("精确查询不会带出无关文档", len(code_hits) == 1)

    name_hits = real.search("示例用户", top_k=5)
    check("人名精确命中", name_hits and name_hits[0][0] == "m3", f"实际 {name_hits}")

    # ------------------------------------------------------------ 7. 接缝
    #
    # 为什么这一段比前面都重要：前面测的是"BM25 算得对不对"，
    # 这一段测的是"**回答路径到底有没有调它**"。
    # 2026-10-25 之前的真实状况是：`memory/bm25.py` 只有本脚本在调，
    # `Retriever.retrieve()` 是纯向量 —— 门禁全绿，"多级检索"名义五级、实际两级。
    # 这正是项目自己审计过的 P0-3 类型（模块存在但主程序不用）。
    section("7. ★★ 接缝：生产检索路径（Retriever.retrieve）真的用了 BM25")

    import tempfile

    import config as _config
    from memory.memory_stream import MemoryStream
    from memory.retrieval import Retriever
    from store.log_store import LogStore

    class _FlatEmbedder:
        """**所有文本都嵌成同一个向量** —— 向量路完全失去区分度。

        这是"字面精确匹配"的极端场景：向量分不出来，只有关键词路能分出来。
        用真实小模型做不到这么干净（它的分数还有一点随机差异）。
        """

        name = "flat"

        def embed(self, text: str) -> list[float]:
            return [1.0, 0.0, 0.0]

    seam_tmp = Path(tempfile.mkdtemp(prefix="scml_bm25_seam_"))
    seam_log = LogStore(seam_tmp / "seam.db")
    seam_stream = MemoryStream(log_store=seam_log, embedder=_FlatEmbedder())
    # 时间戳刻意错开：T710 那条**最旧**。于是纯向量（近因分）天然把它排最后，
    # "关键词路一开就翻上来"才有对比度 —— 否则插入顺序会碰巧把它送到第一。
    seam_stream.write("T710 那个报错码终于修好了", "user_msg", session_id="s",
                      importance=0.5, timestamp="2026-10-25T11:59:00+08:00")
    seam_stream.write("今天天气不错适合出门散步", "user_msg", session_id="s",
                      importance=0.5, timestamp="2026-10-25T12:00:00+08:00")
    seam_stream.write("我最近在准备考试数学", "user_msg", session_id="s",
                      importance=0.5, timestamp="2026-10-25T12:00:01+08:00")
    seam_retriever = Retriever(log_store=seam_log, embedder=_FlatEmbedder(),
                               condensed_store=None)
    query = "T710 报错"

    saved_weight = _config.RETRIEVAL_KEYWORD_WEIGHT
    try:
        _config.RETRIEVAL_KEYWORD_WEIGHT = 0.0
        off_hits = seam_retriever.retrieve(query, top_k=3)
    finally:
        # "打开"的那一次必须用**配置里原本的权重**，不能写死 0.3 ——
        # 写死就把"权重被关掉/没接线"这条注入抵消了，门禁自检抓不到（实测过一次）。
        _config.RETRIEVAL_KEYWORD_WEIGHT = saved_weight
    on_hits = seam_retriever.retrieve(query, top_k=3)

    check("★★ 关掉关键词路时，纯向量分不出这条（第一名不是 T710）",
          "T710" not in str(off_hits[0]["content"]),
          f"实际 {off_hits[0]['content'][:12]}")
    check("★★ 打开关键词路后，含 T710 的那条排到第一",
          "T710" in str(on_hits[0]["content"]),
          f"实际 {on_hits[0]['content'][:12]}")
    check("★★ 命中里带着 keyword_score / fused_score（证明关键词路真的参与了）",
          all("keyword_score" in h and "fused_score" in h for h in on_hits)
          and float(on_hits[0]["keyword_score"]) > 0.0,
          str([(h["content"][:6], h.get("keyword_score")) for h in on_hits]))
    check("★ 融合分在 [0,1]（归一后融合，不是直接相加）",
          all(0.0 <= float(h["fused_score"]) <= 1.0 for h in on_hits),
          str([h["fused_score"] for h in on_hits]))
    check("★ 置信度用的 score 仍是**加权分**，不是融合分（两者都在、不串）",
          all(float(h["score"]) >= 0.0 for h in on_hits)
          and any(abs(float(h["score"]) - float(h["fused_score"])) > 1e-9
                  for h in on_hits),
          str([(round(h["score"], 4), round(h["fused_score"], 4)) for h in on_hits]))

    # ------------------------------------------------------------ 汇总
    print(f"\n{'=' * 46}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("\n失败明细：")
        for item in _failures:
            print(f"  - {item}")
    print(f"{RESULT_MARKER} passed={_passed} failed={_failed}")
    return 1 if _failed else 0


if __name__ == "__main__":
    sys.exit(main())
