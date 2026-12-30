"""分层检索验收（L2 优先 → 不足再下钻 L0）。

对应用户 2026-10-14 的要求：
    "检索的话，我建议**优先从经验层开始检索**：**向上**还能翻到对应的哲学原理，
     **向下**还能翻到对应的例子。"（`层间检索与混层提取.md`）

要验的六件事：
    ① L2 有命中且分数够 → **只用 L2**，不下钻（省上下文）
    ② L2 没有 → 下钻 L0，`layer` 正确变成 `log`
    ③ L2 分数不足 → 下钻（附录 E.3-① 的降级路径）
    ④ 横向展开：命中一条 → 带出**同原理**的其它领域实例
    ⑤ 展开有封顶、有折扣，且**不同原理的不误连**
    ⑥ 向后兼容：`condensed_store=None` 时行为与 M1 完全一致

直接跑：  python verify_layered_retrieval.py
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

RESULT_MARKER = "SCML-VERIFY"

# 故障注入：只给 tools/gate_selfcheck_layered.py 用（CODING_STANDARDS §六.6）。
_INJECTIONS = {
    "always_drilldown": lambda: _inject_always_drilldown(),
    "no_expand_cap": lambda: _inject_no_expand_cap(),
    "no_sibling_discount": lambda: _inject_no_sibling_discount(),
    "break_backward_compat": lambda: _inject_break_backward_compat(),
    "touch_l0_ids": lambda: _inject_touch_l0_ids(),
    "sibling_ignores_query": lambda: _inject_sibling_ignores_query(),
}


def _inject_sibling_ignores_query() -> None:
    """兄弟项不看自己的 query 相似度，直接继承命中项分数（审计 P2 旧行为）。"""
    from memory import retrieval as ret

    def patched(self, hits, limit, skip, query_emb=None):
        seen = {str(h.get("id")) for h in hits}
        extra = []
        for hit in hits:
            principle = hit.get("principle")
            if not principle:
                continue
            for sib in self.condensed_store.list_by_principle(str(principle)):
                sid = str(sib.get("id"))
                if sid in seen or sid in skip:
                    continue
                seen.add(sid)
                sib = dict(sib)
                sib["score"] = float(hit.get("score") or 0.0) * 0.6
                sib["via_principle"] = principle
                extra.append(sib)
        return sorted([*hits, *extra],
                      key=lambda m: float(m.get("score") or 0.0), reverse=True)

    ret.Retriever._expand_by_principle = patched


def _inject_touch_l0_ids() -> None:
    """复现 2026-10-20 审计抓到的接线错误：把 L0 的 memory_ids 当 L2 ID。"""
    from agent import graph

    original = graph.Nodes.retrieve

    def patched(self, state):
        result = original(self, state)
        result["retrieved_condensed_ids"] = list(state.get("memory_ids") or [])
        return result

    graph.Nodes.retrieve = patched


def _inject_always_drilldown() -> None:
    """L2 命中之后仍然下钻日志层 —— "压缩"白做，还白占上下文。"""
    import memory.retrieval as ret

    original = ret.Retriever.retrieve_layered

    def patched(self, query, top_k=None, **kwargs):
        kwargs["drilldown"] = True
        result = original(self, query, top_k, **kwargs)
        # 强制把下钻阈值顶到最高，使"分数永远不足"
        import config as cfg
        cfg.DRILLDOWN_SCORE_THRESHOLD = 2.0
        cfg.L2_DRILLDOWN_BASE_SIMILARITY = 2.0
        return original(self, query, top_k, **kwargs)

    ret.Retriever.retrieve_layered = patched


def _inject_no_expand_cap() -> None:
    """横向展开不封顶 —— 同原理几十个实例全带上来。"""
    from memory import retrieval as ret

    def patched(self, hits, limit, skip, query_emb=None):
        seen = {str(h.get("id")) for h in hits}
        extra: list[dict] = []
        for hit in hits:
            principle = hit.get("principle")
            if not principle:
                continue
            for sib in self.condensed_store.list_by_principle(str(principle)):
                sid = str(sib.get("id"))
                if sid in seen or sid in skip:
                    continue
                seen.add(sid)
                sib = dict(sib)
                sib["score"] = float(hit.get("score") or 0.0) * 0.6
                sib["via_principle"] = principle
                extra.append(sib)
        merged = [*hits, *extra]
        merged.sort(key=lambda m: float(m.get("score") or 0.0), reverse=True)
        return merged

    ret.Retriever._expand_by_principle = patched


def _inject_no_sibling_discount() -> None:
    """兄弟项不打折 —— "同族"顶到"直接命中"前面。"""
    from memory import retrieval as ret

    original = ret.Retriever._expand_by_principle

    def patched(self, hits, limit, skip, query_emb=None):
        result = original(self, hits, limit, skip, query_emb)
        for item in result:
            if item.get("via_principle"):
                # 折扣设成 1.0 以上 → 兄弟反超直接命中
                item["score"] = float(item.get("score") or 0.0) / 0.6 * 1.5
        result.sort(key=lambda m: float(m.get("score") or 0.0), reverse=True)
        return result

    ret.Retriever._expand_by_principle = patched


def _inject_break_backward_compat() -> None:
    """不给浓缩层时也强行走浓缩层分支 → M1 的向后兼容被破坏。"""
    import memory.retrieval as ret

    original = ret.Retriever.retrieve_layered

    def patched(self, query, top_k=None, **kwargs):
        result = original(self, query, top_k, **kwargs)
        # 没有浓缩层时，故意把 layer 报成 condensed
        if self.condensed_store is None:
            result["layer"] = ret.LAYER_CONDENSED
        return result

    ret.Retriever.retrieve_layered = patched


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

TMP_DIR = Path(tempfile.gettempdir()) / "scml_layered_check"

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


def reset_tmp() -> None:
    import time

    if not TMP_DIR.exists():
        TMP_DIR.mkdir(parents=True)
        return
    # ⚠️ 删不掉就**直接报错**，不许静默继续。
    #
    # 旧写法（本仓库有 10 个 verify_*.py 是这么写的）重试 5 次后什么都不做，
    # 然后 `mkdir(parents=True)` —— 于是测试会在**上一次留下的残留库**上跑。
    # 实测后果（2026-10-15）：`verify_jobs.py` 间歇性报
    # 「租约过期后回收了 1 条 实际 0」—— 那不是代码错，是残留库让计数不对，
    # 而且只偶尔出现，极难定位。
    #
    # 按项目准则「不许静默失败」：环境没弄干净就必须说出来。
    # （`verify_batch1.py` 从一开始就是正确写法，注释里写明过这个理由 ——
    #   这 10 个文件是退化的副本，现在对齐回去。）
    last_error: Exception | None = None
    for _ in range(5):
        try:
            shutil.rmtree(TMP_DIR)
            TMP_DIR.mkdir(parents=True)
            return
        except PermissionError as exc:
            last_error = exc
            time.sleep(0.3)
    raise RuntimeError(
        f'测试临时目录删不掉：{TMP_DIR}' + chr(10)
        + f'  最后一次错误：{last_error}' + chr(10)
        + '  —— 多半是还有未关闭的 SQLite 连接（Windows 会锁库）。' + chr(10)
        + '  —— 绝不能静默继续：测试会在残留库上跑，给出假红或假绿。'
    )


def main() -> int:
    reset_tmp()

    import config
    from embedding import MockEmbedder, make_test_vector
    from memory.memory_stream import MemoryStream
    from memory.retrieval import LAYER_CONDENSED, LAYER_LOG, Retriever
    from store.condensed_store import CondensedStore
    from store.log_store import LogStore

    embedder = MockEmbedder()
    log = LogStore(TMP_DIR / "layered.db")
    condensed = CondensedStore(TMP_DIR / "layered.db")
    stream = MemoryStream(log_store=log, embedder=embedder)

    # ⚠️ 造数据的原则：**查询向量与结论向量必须语义对齐**，否则测不出"L2 优先"。
    #
    # 第一版我用 `make_test_vector("微分方程")` 当查询、`make_test_vector("微分方程的解法")`
    # 当结论向量 —— 两个不同种子，哈希向量近似正交 → 相关度极低 →
    # 分数低于下钻阈值 → 走进下钻分支，11 条断言全崩。
    # **那是测试数据的问题，不是实现的问题**（真实链路里查询与结论是语义相关的）。
    #
    # 这一版用**真实嵌入**（MockEmbedder）让查询与结论的文本对齐：
    # 相关度会接近 1.0，稳稳高于下钻阈值。
    TOPIC = "微分方程直接解解不出来 我换元变成标准方程解"
    topic_vec = embedder.embed(TOPIC)          # ← 用真嵌入，别用别的种子

    # 日志层：两条原话
    log_id_1 = stream.write(TOPIC, "user_msg", session_id="s1", domain="study")
    log_id_2 = stream.write("某门课的条件概率我总是搞混", "user_msg",
                            session_id="s1", domain="study")

    cond_id = condensed.add(
        "面对难以直接解的方程，用户会改用换元把它化成标准形式再解",
        list(topic_vec), [log_id_1],
        type="summary", domain="study", importance=0.8, principle="扬长避短",
    )
    # 同原理的另一个领域实例（应该被横向带出来）
    sib_id = condensed.add(
        "遇到强敌先避开 等对方衰弱再集中力量解决",
        list(make_test_vector("军事策略")), [],
        type="summary", domain="novel", importance=0.7, principle="扬长避短",
    )
    # 不同原理（绝不能被带出来）
    other_id = condensed.add(
        "先把会做的题做完 难题留后面",
        list(make_test_vector("考试策略")), [],
        type="summary", domain="study", importance=0.7, principle="分而治之",
    )

    retriever = Retriever(log_store=log, embedder=embedder, condensed_store=condensed)

    # ------------------------------------------------------------ 1. L2 优先
    section("1. L2 优先：浓缩层分数够时**只用它**，不下钻")

    result = retriever.retrieve_layered(TOPIC, top_k=5)
    check("返回结构含 hits / layer / drilldown",
          {"hits", "layer", "drilldown"} <= set(result), f"实际 {set(result)}")
    check("★ 命中浓缩层（layer=condensed）", result["layer"] == LAYER_CONDENSED,
          f"实际 {result['layer']}")
    check("★ 没有下钻（省上下文）", result["drilldown"] is False)
    check("命中的是那条结论", any(h["id"] == cond_id for h in result["hits"]),
          f"实际 {[h.get('id') for h in result['hits']]}")
    check("结果里带了 principle（向上翻原理用）",
          any(h.get("principle") == "扬长避短" for h in result["hits"]))
    check("结果被标成 layer=condensed（调用方看得出这是结论不是原话）",
          all(h.get("layer") == LAYER_CONDENSED for h in result["hits"]))
    check("结果字段与日志层**同形**（content / timestamp 都在）",
          all({"content", "timestamp", "score"} <= set(h) for h in result["hits"]),
          "不同形的话，agent/graph.py 和 IM 适配器会崩")
    check("浓缩层的 content 来自 summary",
          any("换元把它化成标准形式" in (h.get("content") or "") for h in result["hits"]))

    # ------------------------------------------------------------ 2. 下钻
    section("2. 下钻：L2 没有 → 落到 L0")

    result2 = retriever.retrieve_layered("完全不相关的另一个话题", top_k=5)
    check("L2 无命中时下钻到日志层", result2["layer"] == LAYER_LOG,
          f"实际 {result2['layer']}")
    check("下钻时 drilldown 为真", result2["drilldown"] is True)
    check("下钻结果都来自日志层",
          all(h.get("layer") == LAYER_LOG for h in result2["hits"]))

    # ------------------------------------------------------------ 3. 分数不足也下钻
    section("3. 分数不足 → 下钻（附录 E.3-① 的降级路径）")

    # 对照：分数够的时候不下钻
    baseline = retriever.retrieve_layered(TOPIC, top_k=3)
    check("分数够的时候不下钻（对照组）", baseline["drilldown"] is False,
          f"top_score={baseline['top_score']:.3f}")

    # ⚠️ 阈值必须设成**严格大于满分**，才谈得上"分数不足"。
    #    第一版设 0.99，但 top_score=1.000（查询与结论向量完全对齐）→ 仍不下钻。
    original = config.DRILLDOWN_SCORE_THRESHOLD
    original_l2 = config.L2_DRILLDOWN_BASE_SIMILARITY
    config.DRILLDOWN_SCORE_THRESHOLD = 2.0
    config.L2_DRILLDOWN_BASE_SIMILARITY = 2.0
    try:
        result4 = retriever.retrieve_layered(TOPIC, top_k=3)
        check("★ 顶层分数低于阈值时下钻", result4["drilldown"] is True,
              f"top_base={result4.get('top_base_similarity'):.3f}，L2 阈值 2.0")
        check("下钻后 layer 变成 log", result4["layer"] == LAYER_LOG,
              f"实际 {result4['layer']}")
        check("下钻后结果来自日志层",
              all(h.get("layer") == LAYER_LOG for h in result4["hits"]),
              f"实际 {[h.get('layer') for h in result4['hits']]}")
    finally:
        config.DRILLDOWN_SCORE_THRESHOLD = original
        config.L2_DRILLDOWN_BASE_SIMILARITY = original_l2

    # 可以用 drilldown=False 关掉降级
    config.DRILLDOWN_SCORE_THRESHOLD = 2.0
    config.L2_DRILLDOWN_BASE_SIMILARITY = 2.0
    try:
        result5 = retriever.retrieve_layered(TOPIC, top_k=3, drilldown=False)
        check("drilldown=False 时不降级（仍用浓缩层）",
              result5["drilldown"] is False and result5["layer"] == LAYER_CONDENSED,
              f"实际 layer={result5['layer']} drilldown={result5['drilldown']}")
    finally:
        config.DRILLDOWN_SCORE_THRESHOLD = original
        config.L2_DRILLDOWN_BASE_SIMILARITY = original_l2

    # ------------------------------------------------------------ 4. 横向展开
    section("4. 横向展开：命中一条 → 带出同原理的其它领域实例")

    # 这一节测“展开机制本身”（封顶/折扣/标记），把相关性门槛临时关掉；
    # 门槛由下面的 4b 单独测。否则近正交的兄弟会被新门槛正确挡掉，
    # 测不到展开路径。
    saved_sib_min = config.RETRIEVAL_SIBLING_MIN_SIMILARITY
    config.RETRIEVAL_SIBLING_MIN_SIMILARITY = -1.0

    # ⚠️ 这一节必须用**受控的库**，否则测不到"展开"这个机制。
    #
    # 踩过的坑：第一版在主库里测，兄弟项 base 只有 0.0625（近似正交），
    # 但库里只有 3 条记录 —— 而 `retrieve_layered` 内部取 `top_k*2` 条候选，
    # **候选数大于库容量时，库里所有东西都会被召回**，
    # 于是兄弟项以"直接命中"的身份进来，`via_principle` 永远为 None，
    # 展开那段代码根本没执行。断言失败，但**失败原因是测试没设计对**。
    #
    # 这里建一个记录更多的库，让兄弟项**只能靠展开进来**。
    exp_db = TMP_DIR / "expand.db"
    exp_cond = CondensedStore(exp_db)
    exp_log = LogStore(exp_db)
    anchor_text = "锚点话题：换元解微分方程"

    anchor_id = exp_cond.add(anchor_text, list(embedder.embed(anchor_text)), [],
                 type="summary", domain="study", importance=0.8, principle="扬长避短")
    # 兄弟：同原理、**另一个领域**、向量与查询近似正交（只能靠展开进来）
    exp_sib = exp_cond.add("遇到强敌先避开 等对方衰弱再集中力量解决",
                           list(make_test_vector("军事策略")), [],
                           type="summary", domain="novel", importance=0.7,
                           principle="扬长避短")
    # 不同原理（绝不能靠展开混进来）
    exp_other = exp_cond.add("先把会做的题做完 难题留后面",
                             list(make_test_vector("考试策略")), [],
                             type="summary", domain="study", importance=0.7,
                             principle="分而治之")
    # 填充：把库撑大，使 top_k*2 的候选窗口收得住
    for i in range(10):
        exp_cond.add(f"填充记录 {i}", list(make_test_vector(f"填充内容{i}")), [],
                     type="summary", domain="study", principle=f"无关原理{i}")

    exp_retriever = Retriever(log_store=exp_log, embedder=embedder,
                              condensed_store=exp_cond)

    # 先确认前提：不展开时，兄弟项**不在**结果里（否则下面的断言没有意义）
    no_expand = exp_retriever.retrieve_layered(
        anchor_text, top_k=2, expand_principle=False)["hits"]
    check("前提确认：不展开时兄弟项确实不在结果里",
          all(h.get("id") != exp_sib for h in no_expand),
          f"实际 {[h.get('content', '')[:14] for h in no_expand]} —— "
          f"前提不成立的话，'展开起作用'就测不出来")

    # 直接测展开函数：这里要验“封顶/折扣/标记”，不依赖向量召回窗口。
    anchor_record = dict(exp_cond.get(anchor_id))
    anchor_record["score"] = 1.0
    siblings_for_anchor = exp_cond.list_by_principle("扬长避短")
    check("前提确认：同原理下有兄弟记录",
          len(siblings_for_anchor) >= 2,
          f"实际 {[(r.get('id'), r.get('principle')) for r in siblings_for_anchor]}")
    check("前提确认：展开上限/门槛/向量都在",
          config.RETRIEVAL_BY_PRINCIPLE_LIMIT > 0
          and config.RETRIEVAL_SIBLING_MIN_SIMILARITY == -1.0
          and bool(anchor_record.get("principle"))
          and bool(siblings_for_anchor[1].get("embedding")),
          f"cap={config.RETRIEVAL_BY_PRINCIPLE_LIMIT} "
          f"min={config.RETRIEVAL_SIBLING_MIN_SIMILARITY} "
          f"principle={anchor_record.get('principle')} "
          f"emb={len(siblings_for_anchor[1].get('embedding') or [])}")
    hits = exp_retriever._expand_by_principle(
        [anchor_record], 20, set(), embedder.embed(anchor_text)
    )
    ids = {h["id"] for h in hits}
    check("★ 同原理的兄弟实例被**展开**带出来了", exp_sib in ids,
          f"实际 {sorted(ids)}")
    check("★ 不同原理的没有靠展开混进来（不误连）",
          all(h.get("via_principle") != "分而治之" for h in hits),
          "实测不同原理的向量相似度高达 0.611（比多数真配对还高），"
          "所以跨域连接只能靠引用，不能靠相似度")
    check("带出来的兄弟带 via_principle 标记（能说清它是怎么来的）",
          any(h.get("id") == exp_sib and h.get("via_principle") == "扬长避短"
              for h in hits),
          f"实际 {[(h.get('id'), h.get('via_principle')) for h in hits]}")

    sib_hit = next((h for h in hits if h.get("via_principle")), None)
    direct_hit = next((h for h in hits if h.get("id") not in (exp_sib, exp_other)), None)
    check("★ 兄弟项分数被打折（排在被直接命中的之后）",
          sib_hit is not None and direct_hit is not None
          and sib_hit["score"] < direct_hit["score"],
          f"兄弟 {sib_hit['score'] if sib_hit else None} vs "
          f"直接命中 {direct_hit['score'] if direct_hit else None}")
    check("兄弟项的分数 = 自己的 query 相似度 × 折扣（不再继承命中项）",
          sib_hit is not None
          and abs(sib_hit["score"]
                  - float(sib_hit.get("base_similarity") or 0.0)
                  * config.RETRIEVAL_SIBLING_DISCOUNT) < 1e-9,
          f"实际 {sib_hit['score'] if sib_hit else None}，"
          f"base={sib_hit.get('base_similarity') if sib_hit else None}")

    check("expand_principle=False 时不展开",
          not any(h.get("via_principle")
                  for h in exp_retriever.retrieve_layered(
                      anchor_text, top_k=4, expand_principle=False)["hits"]))

    # ------------------------------------------------------------ 4b. 兄弟项自己的相关性
    section("4b. ★★ 兄弟项必须自己和 query 相关（不能只靠同原理）")

    class FixedEmbedder:
        """确定性向量：让兄弟项的相关/无关可以精确控制。"""

        def __init__(self, vectors):
            self.vectors = vectors

        def embed(self, text):
            return list(self.vectors.get(str(text), [0.0, 0.0, 1.0]))

    anchor2 = "锚点：换元解微分方程"
    rel_sib_text = "遇到强敌先避开，等对方衰弱再集中力量"
    noise_sib_text = "完全无关的军事策略"
    fixed = FixedEmbedder({
        anchor2: [1.0, 0.0, 0.0],
        rel_sib_text: [0.6, 0.8, 0.0],     # cos = 0.6，高于门槛
        noise_sib_text: [0.0, 1.0, 0.0],   # cos = 0，低于门槛
    })

    sib_db = TMP_DIR / "sibling_relevance.db"
    sib_cond = CondensedStore(sib_db)
    sib_log = LogStore(sib_db)
    anchor_id = sib_cond.add(
        anchor2, [1.0, 0.0, 0.0], [],
        type="summary", domain="study", importance=0.8, principle="扬长避短",
    )
    rel_sib_id = sib_cond.add(
        rel_sib_text, [0.6, 0.8, 0.0], [],
        type="summary", domain="novel", importance=0.7, principle="扬长避短",
    )
    noise_sib_id = sib_cond.add(
        noise_sib_text, [0.0, 1.0, 0.0], [],
        type="summary", domain="novel", importance=0.7, principle="扬长避短",
    )
    # 填充：把直接命中的候选窗口占满，兄弟只能靠展开进来
    for i in range(6):
        sib_cond.add(
            f"填充 {i}", [1.0, 0.0, 0.0], [],
            type="summary", domain="study", principle=f"填充原理{i}",
        )

    config.RETRIEVAL_SIBLING_MIN_SIMILARITY = 0.2
    try:
        sib_retriever = Retriever(
            log_store=sib_log, embedder=fixed, condensed_store=sib_cond
        )
        anchor_hit = sib_cond.get(anchor_id)
        anchor_hit["score"] = 1.0
        expanded = sib_retriever._expand_by_principle(
            [anchor_hit], 10, set(), fixed.embed(anchor2)
        )
        sib_ids = {h["id"] for h in expanded}
        check("★ 自己相关的兄弟被展开", rel_sib_id in sib_ids,
              f"实际 {[(h['id'], (h.get('content') or '')[:12], h.get('via_principle')) for h in expanded]}")
        check("★★ 同原理但自己完全不相关的兄弟**被挡掉**",
              noise_sib_id not in sib_ids, f"实际 {sorted(sib_ids)}")
        rel_hit = next((h for h in expanded if h["id"] == rel_sib_id), None)
        check("★ 兄弟分数 = 自己的 cos × 折扣（不是命中项分数 × 折扣）",
              rel_hit is not None
              and abs(rel_hit["score"] - 0.6 * config.RETRIEVAL_SIBLING_DISCOUNT) < 1e-6,
              f"实际 {rel_hit['score'] if rel_hit else None}")
        check("★ 兄弟带自己的 base_similarity（排查时知道它为什么进来）",
              rel_hit is not None and abs(float(rel_hit.get("base_similarity") or 0) - 0.6) < 1e-6,
              f"实际 {rel_hit.get('base_similarity') if rel_hit else None}")
    finally:
        config.RETRIEVAL_SIBLING_MIN_SIMILARITY = -1.0

    # ------------------------------------------------------------ 5. 展开封顶
    section("5. 展开有封顶（同原理几十个实例不能全带上来）")

    # 20 个兄弟项，向量都离查询很远 → **只有靠展开才能进来** —— 这才测得到 cap
    capped = CondensedStore(TMP_DIR / "cap.db")
    cap_log = LogStore(TMP_DIR / "cap.db")
    cap_text = "锚点话题"
    capped.add(cap_text, list(embedder.embed(cap_text)), [],
               domain="study", principle="某原理", importance=0.9, type="summary")
    for i in range(20):
        capped.add(f"兄弟 {i}", list(make_test_vector(f"兄弟内容{i}")), [],
                   domain="其它", principle="某原理", importance=0.5, type="summary")

    cap_retriever = Retriever(log_store=cap_log, embedder=embedder, condensed_store=capped)

    # ⚠️⚠️ 这里踩过两个坑，都值得记下来：
    #
    # 坑 1（假绿）：第一版断言 `len(siblings) <= cap`，但 `retrieve_layered` 最后会
    #   `[:limit]` 截断 —— **只要 top_k 不大于 cap，断言永远为真**，
    #   它测的其实是 top_k。门禁自检的 `no_expand_cap` 注入把封顶去掉，断言照样绿。
    #
    # 坑 2：想用"超大 top_k 逼出全部兄弟"来修坑 1，**也不行** ——
    #   `retrieve_layered` 内部取 `top_k*2` 条向量候选，top_k=50 时窗口是 100，
    #   **20 个兄弟项全被向量直接召回**，于是 `_expand_by_principle` 一条都不用加。
    #   实测：top_k=4 → 标记 3 条；top_k=8 → 3 条；top_k=50 → **0 条**。
    #   （展开和向量召回在抢同一批记录 —— 这是机制本身的耦合，不是 bug。）
    #
    # 正确做法：**直接测那个纯函数**。`_expand_by_principle(hits, limit, skip)`
    # 是纯函数，"封顶"是它的属性，与向量召回无关。这样测才真的测到封顶。
    anchor_hit = {
        "id": "anchor-1", "score": 1.0, "principle": "某原理",
        "summary": cap_text, "content": cap_text, "type": "summary",
    }
    original_cap = config.RETRIEVAL_BY_PRINCIPLE_LIMIT
    expanded = cap_retriever._expand_by_principle(
        [anchor_hit], 50, set(), embedder.embed(cap_text)
    )
    added = [h for h in expanded if h.get("via_principle")]
    check(f"★ 展开被上限（{original_cap}）**精确**封顶",
          len(added) == original_cap,
          f"实际加进来 {len(added)} 条，上限 {original_cap} —— "
          f"库里有 20 个兄弟项，封顶失效时会全部涌出")
    check("封顶生效时确实带出了兄弟（证明这条断言真的测到了东西）",
          len(added) > 0,
          "如果是 0 条，说明兄弟项一个都没进来，这条断言等于没测")
    check("展开不会把锚点弄丢",
          any(h.get("id") == "anchor-1" for h in expanded))
    check("展开进来的兄弟都带 via_principle 标记",
          all(h.get("via_principle") == "某原理" for h in added))

    config.RETRIEVAL_BY_PRINCIPLE_LIMIT = 0
    try:
        none_added = cap_retriever._expand_by_principle(
        [anchor_hit], 50, set(), embedder.embed(cap_text)
    )
        check("上限设 0 时完全不展开",
              not any(h.get("via_principle") for h in none_added))
    finally:
        config.RETRIEVAL_BY_PRINCIPLE_LIMIT = original_cap

    config.RETRIEVAL_BY_PRINCIPLE_LIMIT = 8
    try:
        more = cap_retriever._expand_by_principle(
        [anchor_hit], 50, set(), embedder.embed(cap_text)
    )
        more_added = [h for h in more if h.get("via_principle")]
        check("上限调大后带出的兄弟变多（证明上限确实在被读）",
              len(more_added) == 8, f"实际 {len(more_added)} 条")
    finally:
        config.RETRIEVAL_BY_PRINCIPLE_LIMIT = original_cap

    # 端到端只确认“真实检索路径不崩、锚点还在”。
    # 展开的封顶/折扣已经由上面的纯函数断言覆盖；不再用 top_k 去赌向量窗口。
    e2e_hits = cap_retriever.retrieve_layered(cap_text, top_k=4)["hits"]
    check("端到端：真实检索路径仍返回锚点",
          any("锚点话题" in (h.get("content") or "") for h in e2e_hits),
          f"实际 {[h.get('content') for h in e2e_hits]}")

    # ------------------------------------------------------------ 6. 向后兼容
    config.RETRIEVAL_SIBLING_MIN_SIMILARITY = saved_sib_min
    section("6. 向后兼容：不给浓缩层时行为与 M1 一致")

    m1_retriever = Retriever(log_store=log, embedder=embedder)   # 没有 condensed_store
    m1_hits = m1_retriever.retrieve(TOPIC, top_k=5)
    check("不传 condensed_store 时 retrieve() 照常工作", len(m1_hits) > 0)
    check("结果都是日志层", all(h["layer"] == LAYER_LOG for h in m1_hits))
    check("带 §6 的三个分项（M1 的行为没变）",
          all({"relevance", "recency", "importance"} <= set(h) for h in m1_hits))

    layered_on_m1 = m1_retriever.retrieve_layered(TOPIC, top_k=5)
    check("没有浓缩层时 retrieve_layered 也会下钻（layer=log）",
          layered_on_m1["layer"] == LAYER_LOG)

    # 两层都空
    empty_log = LogStore(TMP_DIR / "empty.db")
    empty_cond = CondensedStore(TMP_DIR / "empty.db")
    empty_retriever = Retriever(log_store=empty_log, embedder=embedder,
                               condensed_store=empty_cond)
    empty_result = empty_retriever.retrieve_layered("任意", top_k=5)
    check("两层都空时不崩，hits 为空",
          empty_result["hits"] == [] and empty_result["layer"] == "none",
          f"实际 layer={empty_result['layer']}")

    # ------------------------------------------------------------ T2.5 接线
    # 2026-10-20 审计：ScmlMind 之前拿 memory_ids（本轮 L0 原话）去
    # touch_usage，真正的 L2 卡一条都没被刷新。这里用真实 answer 路径验。
    from llm import MockClient
    from memory.scml_mind import build_mind

    usage_mind = build_mind(
        str(TMP_DIR / "usage.db"), llm_client=MockClient(), embedder=MockEmbedder()
    )
    usage_text = "某公司面试材料准备到一半"
    usage_id = usage_mind.condensed_store.add(
        usage_text,
        embedding=MockEmbedder().embed(usage_text),
        source_refs=[],
        status="established",
        evidence_level="confirmed",
    )
    usage_answer = usage_mind.answer(
        usage_text, session_id="usage", history=[]
    )
    used = usage_mind.condensed_store.get(usage_id)
    usage_layer = usage_answer.metrics.get("source_layer")
    check("★★ 回答命中 L2 后，被命中的卡 usage_count 真的增加（不是 L0 ID）",
          usage_layer == "condensed"
          and int(used["usage_count"]) >= 1
          and used["last_validated"] is not None,
          f"layer={usage_layer} usage={used.get('usage_count')} "
          f"last_validated={used.get('last_validated')}")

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
