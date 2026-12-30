"""加权检索。

规格来源：ARCHITECTURE.md §6 检索加权公式（逐项对齐，不重新设计）

    score(m) = w1 · cos_sim(e_query, e_m)
             + w2 · exp(-λ · Δt_hours(m))        # 近因衰减，半衰期 h = ln2/λ
             + w3 · f(importance_m)

    f(x) = x^γ                                    # γ=2

    w1=0.5, w2=0.3, w3=0.2, h=24h, γ=2            # 全部可配

M1 阶段只在日志层检索（§4 的 P2：M2 起才先查浓缩层再下钻）。
结果附带 `score` 与 `layer` 字段（§6 要求，供统计）。

两个规格没写死、但实现必须选一个的边界，这里的选择和理由：

1. **记录没有向量时怎么办**：不抛异常，把 cos 项当 0.0 参与打分。
   理由：一条早期写入、没有向量的记录不该让整次检索崩掉；它只是"相关性算不出来"，
   近因和重要性照常生效。三项权重不重新归一化 —— 归一化会让"没向量"意外变成
   "相对更靠前"，那是更糟的行为。

2. **半衰期换算**：文档写「h = ln2/λ」，所以 λ = ln2 / h。
   半衰期 24h 时，24 小时前的记录近因项正好衰减到 0.5。
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

import config
from embedding import cosine_similarity
from memory import domain as domain_mod

# 记忆来源层（§6 的 layer 字段）
LAYER_LOG = "log"
LAYER_CONDENSED = "condensed"
LAYER_NONE = "none"


def _first_principle(hits: list[dict]) -> str | None:
    """取命中里第一个非空的原理引用（用于向上注入 L3）。"""
    for hit in hits:
        if hit.get("principle"):
            return str(hit["principle"])
    return None


def make_scoped_ref(scope: str, raw_id: str) -> str:
    """共享记录用 `shared:<id>`；私有仍用裸 id（兼容旧断言）。"""
    return f"shared:{raw_id}" if scope == "shared" else str(raw_id)


def split_scoped_ref(ref: str) -> tuple[str, str]:
    text = str(ref or "")
    if text.startswith("shared:"):
        return "shared", text[len("shared:"):]
    return "private", text


def _shape_condensed(record: dict) -> dict:
    """把浓缩层记录整理成与日志层检索结果**同形**的字典。

    为什么必须同形：调用方（`agent/graph.py`、`Mind`、IM 适配器）按统一字段取值。
    如果浓缩层结果缺 `content` / `timestamp`，那些地方全会崩。

    字段映射：
        summary  → content      （都表示"这条记忆讲了什么"）
        created_at → timestamp  （都表示"什么时候形成的"）
        layer    → "condensed"  （关键：让调用方看出这是**结论**不是原话）
    """
    record = dict(record)
    record["content"] = record.get("summary") or ""
    record["timestamp"] = record.get("created_at") or ""
    record["layer"] = LAYER_CONDENSED

    # -------- 三个分项必须**永远是数字**，不能是 None --------
    #
    # ⚠️ 这里曾经是 `record.setdefault("recency", None)`，是个**真 bug**（P0-1 暴露的）：
    #    `main.py:80` 打印命中记忆时写的是 `f"近因{hit['recency']:.3f}"`，
    #    而浓缩层记录没有 recency 字段 → `None.__format__` → TypeError → **CLI 直接崩**。
    #
    #    它一直没被门禁抓到，是因为**主路径从来没接过浓缩层**
    #    （`ScmlMind` 建 `Retriever` 没传 `condensed_store`，见 P0-3）。
    #    所以接上 L2 的第一件事就是把"同形"这件事做对 —— 这正说明
    #    "模块级测试全绿"和"接缝通不通"是两件事。
    #
    # 值的含义：L2 记录的分数在 store 里已经算好了（含 lesson/bridge/门控/suspect/α 五个增强加权）。
    # 这里补的三个分项**只用于展示**（"为什么它排前面"），不参与排序 ——
    # 因为 L2 的排序在 `CondensedStore.search()` 里已经定了。
    # 所以 relevance 取 `base_score`（纯余弦，不含增强倍率），把"相关性"和"增强后总分"分开显示。
    record.setdefault("relevance", float(record.get("base_score") or 0.0))
    # 显式别名：L2 的置信/下钻只认这个**纯余弦**，不认增强后的 score。
    record.setdefault("base_similarity", float(record.get("base_score") or 0.0))
    # ★ 2026-10-27：被判为"助手风格卡"的 L2 降权（人格漂移，见 config 注释）。
    #   判断依据是卡写入时打的 `meta.assistant_style`（由 card_extractor 事后校验）。
    style_meta = record.get("meta") if isinstance(record.get("meta"), dict) else {}
    if record.get("assistant_style") or style_meta.get("assistant_style"):
        record["score"] = float(record.get("score") or 0.0) * float(
            getattr(config, "RETRIEVAL_STYLE_CARD_WEIGHT", 1.0)
        )
    record.setdefault("recency", recency_score(record.get("created_at")))
    record.setdefault("importance", importance_score(record.get("importance")))
    # 兜底：任何一项万一还是 None（比如上游给了脏数据），替换成 0.0。
    # 理由同"信息缺失时保守放行"——缺一项展示信息不该让整次检索崩掉。
    for _key in ("relevance", "recency", "importance"):
        if record.get(_key) is None:
            record[_key] = 0.0
    return record


def _parse_timestamp(text: str | None) -> datetime | None:
    """解析 ISO8601 时间戳。

    容错：结尾的 "Z" 先换成 "+00:00"，否则 Python 3.12 之前的版本会解析失败。
    解析不出来返回 None（调用方按"时间未知"处理），不要让一条脏时间戳炸掉检索。
    """
    if not text:
        return None
    cleaned = text.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        # 没有时区信息的一律按本地时区理解（写入时就是这么产生的）
        parsed = parsed.astimezone()
    return parsed


def recency_score(
    timestamp: str | None,
    now: datetime | None = None,
    halflife_hours: float | None = None,
) -> float:
    """近因项：exp(-λ · Δt_hours)，λ = ln2 / 半衰期。

    · 时间未知（解析失败或为空）→ 返回 0.0，即"这条的时间不提供任何加分"
    · 时间在未来（时钟漂移）→ 按 0 小时算，不允许超过 1.0
    """
    halflife = config.RECENCY_HALFLIFE_H if halflife_hours is None else halflife_hours
    if halflife <= 0:
        raise ValueError(f"半衰期必须是正数，收到 {halflife}")
    parsed = _parse_timestamp(timestamp)
    if parsed is None:
        return 0.0
    reference = now or datetime.now(timezone.utc).astimezone()
    delta_hours = (reference - parsed).total_seconds() / 3600.0
    if delta_hours < 0:
        delta_hours = 0.0
    decay_lambda = math.log(2.0) / halflife
    return math.exp(-decay_lambda * delta_hours)


def importance_score(importance: Any, gamma: float | None = None) -> float:
    """重要性项：f(x) = x^γ，γ 默认 2，放大高重要性之间的差异。

    先夹到 [0, 1] 再取幂：脏数据（写了个 5 或者 -1）不该产生离谱分数。
    """
    exponent = config.IMPORTANCE_GAMMA if gamma is None else gamma
    try:
        value = float(importance)
    except (TypeError, ValueError):
        value = 0.0
    value = min(1.0, max(0.0, value))
    return value ** exponent


def speaker_weight(memory: dict) -> float:
    """说话人权重：**助手自己的话降权**（2026-10-27）。

    为什么：检索回来的助手原话会被模型当成"我一贯如此"的证据，
    人格因此越聊越固化。降权之后它仍能用于"接梗/连续性"，
    但不再压过用户说的话。
    """
    kind = str(memory.get("type") or memory.get("speaker") or "")
    if kind in {"assistant_msg", "assistant"}:
        return float(getattr(config, "RETRIEVAL_ASSISTANT_WEIGHT", 1.0))
    return 1.0


def score_memory(
    query_embedding: list[float],
    memory: dict,
    now: datetime | None = None,
    halflife_hours: float | None = None,
    gamma: float | None = None,
    gate: float = 1.0,
) -> dict:
    """给一条记忆打分，返回分数明细。

    返回的字典里带上三个分项，是为了让"为什么它排在前面"可以直接看出来 ——
    检索排错了要能一眼看出是相关度、近因还是重要性出的问题。

    `gate` 是**领域门控系数**（§6.1），由调用方算好传进来，默认 1.0（不降权）。
    为什么由调用方算：门控要看"记录领域 vs 查询领域"，而查询领域是**整次检索**
    的属性，不该每条记录各算一遍。
    """
    relevance = cosine_similarity(query_embedding, memory.get("embedding") or [])
    recency = recency_score(memory.get("timestamp"), now=now, halflife_hours=halflife_hours)
    importance = importance_score(memory.get("importance"), gamma=gamma)

    total = (
        config.RETRIEVAL_W1 * relevance
        + config.RETRIEVAL_W2 * recency
        + config.RETRIEVAL_W3 * importance
    )
    weight = speaker_weight(memory)
    return {
        # ⚠️ 只乘在 `score`（排序/置信用）上，**不动 `base_score`**：
        #    base_score 是纯相关×近因×重要，L2 下钻与置信分级认它，
        #    把说话人权重混进去会让阈值语义漂移。
        "score": total * gate * weight,
        "base_score": total,
        "relevance": relevance,
        "recency": recency,
        "importance": importance,
        "gate": gate,
        "speaker_weight": weight,
    }


class Retriever:
    """分层检索：**L2 浓缩层优先 → 不足再下钻 L0 日志层**。

    规格依据：§4 P2 / P4（渐进披露）+ 附录 E.3-①（置信度分级与降级路径）

        用户 2026-10-14 的原话：
        > "**优先从经验层开始检索**：向上还能翻到对应的哲学原理，
        >  向下还能翻到对应的例子。"

    ## 为什么 L2 优先（不是"顺手先查一下"）

    实测（`哲学层用法.md`）表明：**L2 是唯一好检索的层**。

    | 层 | 能不能被检索到 |
    |---|---|
    | **L2 经验**（领域内） | ✅ 好检索 —— 这正是它"以通用性换可检索性"换来的 |
    | L2 ↔ L2（跨领域） | ❌ 判别力 0.051 |
    | **L3 原理** | ❌ 太抽象，不能当检索目标；只能**当分组键**被 L2 带着走 |
    | L0 原话 | ✅ 好检索，但**碎、重复、占上下文** |

    所以顺序是：**先拿 L2 的结论**（省且准），**不够才下钻原话**（准但费）。

    ## 三条链在这里怎么走

        命中 L2 ──┬─ 结果自带 `principle` → 上层可据此注入 L3 原理（向上）
                  ├─ `expand_principle=True` 时横向展开同原理的**其它领域**实例
                  └─ 顶层分数不足 → 下钻 L0（向下），结果带 `layer="log"`

    ## 向后兼容

    `condensed_store=None` 时行为与 M1 完全一致（只查日志层）。
    这样现有的批次 2/3 验收脚本不用改，它们验的是**日志层检索本身**。
    """

    def __init__(
        self,
        log_store,
        embedder=None,
        condensed_store=None,
        shared_condensed_store=None,
    ) -> None:
        self.log_store = log_store
        self.condensed_store = condensed_store
        # ★ Java 式继承（2026-10-23）：共享基类库 + 用户私有库。
        # 只读共享，不自动往共享写（防止把私人对话泄露给其他用户）。
        self.shared_condensed_store = shared_condensed_store
        if embedder is None:
            from embedding import get_embedder

            embedder = get_embedder()
        self.embedder = embedder

    # ------------------------------------------------------------ 分层检索
    def retrieve_layered(
        self,
        query: str,
        top_k: int | None = None,
        *,
        now: datetime | None = None,
        exclude_ids: set[str] | list[str] | None = None,
        query_domain: str | None = None,
        expand_principle: bool = True,
        drilldown: bool = True,
    ) -> dict:
        """分层检索。返回 `{"hits": [...], "layer": "condensed"|"log", "drilldown": bool, ...}`。

        `layer` 的取值与含义（§7 的埋点就要这个字段来区分"召回坏了"还是"排序坏了"）：
            `"condensed"` —— 只用浓缩层就够（快路径命中）
            `"log"`       —— 下钻到了日志层
            `"none"`      —— 两层都没有

        ## 下钻判据用 `DRILLDOWN_SCORE_THRESHOLD`

        规格附录 E.3-①：高置信直接用、中置信附"基于既往经验"、低置信**主动降级下钻**。
        这里只做"要不要下钻"的判定；置信度分级由 `agent/graph.py` 的 `grade_score` 负责。

        ⚠️ **下钻不是"补充几条"** —— 它是把答案的来源换成原话。
        所以命中浓缩层且分数够时，**故意不返回原话**：那些原话又长又碎，
        而浓缩层里已经有结论了（这正是压缩的意义）。
        """
        limit = config.RETRIEVAL_TOP_K if top_k is None else int(top_k)
        skip = set(exclude_ids or ())
        query_emb = self.embedder.embed(query)

        condensed_hits: list[dict] = []
        if self.condensed_store is not None and limit > 0:
            condensed_hits = self.condensed_store.search(
                query_emb, top_k=limit * 2,     # 多取几条，展开同族后还要截断
                domain=query_domain,
            )
            condensed_hits = [h for h in condensed_hits if h.get("id") not in skip]

        # ★ 共享基类库：默认继承，但分数略低（私有记忆优先）。
        # 只读；本系统不会把用户对话自动写进共享库。
        if (
            getattr(config, "SHARED_MEMORY_ENABLED", True)
            and self.shared_condensed_store is not None
            and self.shared_condensed_store is not self.condensed_store
            and limit > 0
        ):
            shared_hits = self.shared_condensed_store.search(
                query_emb, top_k=limit * 2, domain=query_domain,
            )
            for hit in shared_hits:
                raw_id = str(hit.get("id"))
                if raw_id in skip or f"shared:{raw_id}" in skip:
                    continue
                hit = dict(hit)
                hit["memory_id"] = raw_id
                hit["id"] = make_scoped_ref("shared", raw_id)
                hit["scope"] = "shared"
                hit["score"] = float(hit.get("score") or 0.0) * float(
                    config.SHARED_MEMORY_WEIGHT
                )
                condensed_hits.append(hit)
            condensed_hits.sort(
                key=lambda h: float(h.get("score") or 0.0), reverse=True
            )

        # 横向展开：把同一原理下**其它领域**的实例带上来
        if expand_principle and condensed_hits:
            condensed_hits = self._expand_by_principle(
                condensed_hits, limit, skip, query_emb
            )

        top_score = float(condensed_hits[0]["score"]) if condensed_hits else 0.0
        # L2 的置信/下钻只看纯余弦：增强倍率（lesson/bridge/α…）会把分数
        # 推到 1 以上，和 L0 的加权分不可比（审计 2026-10-20）。
        top_base = (
            float(condensed_hits[0].get("base_score") or 0.0)
            if condensed_hits else 0.0
        )
        need_drill = (not condensed_hits) or (
            drilldown
            and top_base < config.L2_DRILLDOWN_BASE_SIMILARITY
        )

        if condensed_hits and not need_drill:
            hits = [_shape_condensed(h) for h in condensed_hits[:limit]]
            return {
                "hits": hits, "layer": LAYER_CONDENSED,
                "drilldown": False, "top_score": top_score,
                "top_base_similarity": top_base,
                "principle": _first_principle(condensed_hits),
                # ⚠️ 这一项在**两条返回路径上都必须有**。
                #    早先只有下钻那条路带它，于是"L2 命中"时上游拿到的是 None
                #    （接缝测试实测：condensed_available=None）。
                #    返回结构随分支变化是接缝缺陷的常见来源 ——
                #    调用方没法知道该不该 `if key in result`，只能到处写兜底。
                "condensed_available": len(condensed_hits),
            }

        # 下钻日志层：**先做语义下钻**（为当前问题找更相关的原话）。
        #
        # 审计 2026-10-20：旧实现先沿 source_refs 取原话，只要拿到就停止。
        # 但 source_refs 回答的是“这张卡从哪来”，不保证这些原话对当前 query
        # 相关；实测会把 query 不相关的来源句也带回来。
        # 因此正常回答走 semantic_drilldown；provenance_trace 只在
        # “为什么这么记得/要引用依据”时单独调用。
        hits: list[dict] = []
        trace_info: dict[str, Any] = {}
        if need_drill:
            hits = self.semantic_drilldown(
                query,
                top_k=limit,
                now=now,
                exclude_ids=skip,
                query_domain=query_domain,
            )
            trace_info = {"traced": False, "drilldown_kind": "semantic"}
        layer = LAYER_LOG if hits else (LAYER_CONDENSED if condensed_hits else LAYER_NONE)
        result = {
            "hits": hits, "layer": layer,
            "drilldown": bool(need_drill and hits),
            "top_score": top_score,
            "top_base_similarity": top_base,
            "condensed_available": len(condensed_hits),
        }
        result.update(trace_info)
        return result

    def semantic_drilldown(
        self,
        query: str,
        *,
        top_k: int | None = None,
        now: datetime | None = None,
        exclude_ids: set[str] | list[str] | None = None,
        query_domain: str | None = None,
    ) -> list[dict]:
        """为**当前 query** 在 L0 里找更相关的原话（不是查来源）。

        和 `provenance_trace` 的分工：

        | 动作 | 回答的问题 | 用什么 |
        |---|---|---|
        | `semantic_drilldown` | “这句话有没有更相关的原话？” | query 向量 |
        | `provenance_trace` | “这张卡从哪几条原话来的？” | `source_refs` |

        下钻必须包含 archived：T2.7 脱钩后原文默认不检索，
        但“翻回原话”正是脱钩敢做的理由。
        """
        return self.retrieve(
            query,
            top_k=top_k,
            include_archived=True,
            now=now,
            exclude_ids=exclude_ids,
            query_domain=query_domain,
        )

    def phenomena(
        self, session_id: str | None = None, *, limit: int = 5
    ) -> list[dict]:
        """显式取 L1 统计（不参与常规检索；给“为什么”和调试用）。"""
        if self.condensed_store is None:
            return []
        return self.condensed_store.list_l1(session_id, limit=limit)

    def provenance_trace(self, card: dict | str) -> dict:
        """顺着一条 L2 卡的 `source_refs` 取回原始记录。

        只在“为什么这么记得/要引用依据/候选冲突”时调用；
        **不参与正常回答的候选生成**（审计 2026-10-20）。
        """
        from memory.drilldown import trace_sources

        record = card
        scope = "private"
        raw_id = ""
        if isinstance(card, str):
            scope, raw_id = split_scoped_ref(card)
        else:
            scope = str((card or {}).get("scope") or "private")
            raw_id = str((card or {}).get("memory_id") or (card or {}).get("id") or "")
            if raw_id.startswith("shared:"):
                scope, raw_id = "shared", raw_id[len("shared:"):]
        if isinstance(card, str):
            store = (
                self.shared_condensed_store
                if scope == "shared" else self.condensed_store
            )
            record = store.get(raw_id) if store is not None else {}
        return trace_sources(record or {}, self.log_store)

    def _expand_by_principle(
        self,
        hits: list[dict],
        limit: int,
        skip: set[str],
        query_emb: list[float],
    ) -> list[dict]:
        """把命中记录的同原理「兄弟」实例带上来（跨域扩散）。

        用户原话："向上还能翻到对应的哲学原理" + "向下还能翻到对应的例子"。
        这里做的是**横向**那一维：同一原理在别的领域长什么样。

        ⚠️ **不能无限扩**：同一条原理下可能有几十个实例，
        全带上来会把上下文撑爆、也会把无关领域的例子塞进去。
        所以由 `RETRIEVAL_BY_PRINCIPLE_LIMIT` 封顶，且**兄弟项的分数打一个折扣**
        （它们没被查询直接命中，只是"同族"，相关性弱于直接命中项）。

        ⚠️ 2026-10-20 审计：兄弟项不能直接继承命中项分数。
        它必须**自己**和 query 有一点相关性（`RETRIEVAL_SIBLING_MIN_SIMILARITY`），
        否则同原理会把完全无关的领域实例带进来。
        """
        seen = {str(h.get("id")) for h in hits}
        extra: list[dict] = []
        cap = int(config.RETRIEVAL_BY_PRINCIPLE_LIMIT)
        if cap <= 0:
            return hits
        min_similarity = float(config.RETRIEVAL_SIBLING_MIN_SIMILARITY)

        for hit in hits:
            principle = hit.get("principle")
            if not principle:
                continue
            stores = [(self.condensed_store, "private")]
            if (
                getattr(config, "SHARED_MEMORY_ENABLED", True)
                and self.shared_condensed_store is not None
                and self.shared_condensed_store is not self.condensed_store
            ):
                stores.append((self.shared_condensed_store, "shared"))
            for store, scope in stores:
                if store is None:
                    continue
                siblings = store.list_by_principle(str(principle))
                for sib in siblings:
                    raw_id = str(sib.get("id"))
                    sid = make_scoped_ref(scope, raw_id)
                    if sid in seen or raw_id in seen or sid in skip or raw_id in skip:
                        continue
                    # 兄弟项自己的 query 相似度：不继承命中项，也不跳过这一步。
                    base = cosine_similarity(
                        query_emb, sib.get("embedding") or []
                    )
                    if base < min_similarity:
                        continue
                    seen.add(sid)
                    sib = dict(sib)
                    sib["memory_id"] = raw_id
                    sib["id"] = sid
                    sib["scope"] = scope
                    sib["base_score"] = base
                    sib["base_similarity"] = base
                    sib["relevance"] = base
                    # 兄弟项按自己的相关度打折，而不是"命中项分数 × 折扣"。
                    sib["score"] = base * config.RETRIEVAL_SIBLING_DISCOUNT
                    if scope == "shared":
                        sib["score"] *= float(config.SHARED_MEMORY_WEIGHT)
                    sib["via_principle"] = principle
                    extra.append(sib)
                    if len(extra) >= cap:
                        break
                if len(extra) >= cap:
                    break
            if len(extra) >= cap:
                break

        merged = [*hits, *extra]
        merged.sort(key=lambda m: (float(m.get("score") or 0.0), m.get("created_at") or ""),
                    reverse=True)
        return merged

    # ------------------------------------------------------------ 日志层检索
    def retrieve(
        self,
        query: str,
        top_k: int | None = None,
        include_archived: bool | None = None,
        now: datetime | None = None,
        exclude_ids: set[str] | list[str] | None = None,
        query_domain: str | None = None,
    ) -> list[dict]:
        """按加权公式取 top-k。

        参数：
            query            用户输入
            top_k            取前几条；默认 config.RETRIEVAL_TOP_K
            include_archived 归档记录是否参与；默认 config.RETRIEVAL_INCLUDE_ARCHIVED（False）
            now              打分基准时刻；测试里传固定值以保证可复现
            exclude_ids      要排除的记忆 id（见下面的说明）
            query_domain     查询所属领域；给了就启用**领域门控**（§6.1）

        ⚠️ `exclude_ids` 不是可有可无的便利参数，它修的是一个真实缺陷：
            写入管线是「remember 先写 → retrieve 后查」，所以本轮刚写进去的那条
            **必然被检索出来，而且因为查询和它内容完全相同、哈希向量一致，
            相关度恒为 1.0，永远占榜首**。两个后果：
              ① 白占一个上下文位置（那句话本来就以"当前输入"的形式在对话里）；
              ② 更糟的是，它会被当成"既往记忆"注入 prompt，把模型带偏到
                 "用户以前说过这句" —— 而这明明是他刚刚说的。
            所以调用方要把本轮的 memory_ids 传进来排除掉。

        ⚠️ `query_domain` 与门控（本机实测见 `检索降噪实测.md` 第五节）：
            实测 study 查询的 top5 里有 9% 是跨域记录；加上门控（w_gate ≤ 0.8）
            后降到 **0%**，且同域 top1 一条不塌。所以只要是跨领域混装的库，
            这个参数就值得传。
            传 None = 不启用门控（旧行为，向后兼容）。

            两条容易搞错的约定：
              · **没有 domain 的记录门控系数取 1.0**（缺信息 ≠ 领域不匹配）
              · 检测到**抽象/类比意图**时门控放宽到 1.0（规格 §6.1 明确要求 ——
                用户问"这两者有什么共通本质"时，跨域记录正是他要的）

        返回：每条是记忆 dict 加上 score / relevance / recency / importance / layer。
        """
        limit = config.RETRIEVAL_TOP_K if top_k is None else int(top_k)
        want_archived = (
            config.RETRIEVAL_INCLUDE_ARCHIVED if include_archived is None else include_archived
        )
        if limit <= 0:
            return []

        skip = set(exclude_ids or ())
        query_embedding = self.embedder.embed(query)

        # 门控：只有调用方给了 query_domain 才启用；抽象意图时整体放宽到 1.0
        gate_enabled = bool(query_domain)
        if gate_enabled and domain_mod.is_abstract_intent(query):
            gate_enabled = False

        # 候选集：M1 直接从日志层拉。为了不因为"取最近 N 条"而漏掉旧的高分记忆，
        # 这里按全量拉——本机记忆量是几百到几千条，全量打分是毫秒级。
        candidates = self._candidates(want_archived)

        scored: list[dict] = []
        for memory in candidates:
            if memory.get("id") in skip:
                continue
            gate = (
                domain_mod.gate_factor(memory.get("domain"), query_domain)
                if gate_enabled
                else 1.0
            )
            detail = score_memory(query_embedding, memory, now=now, gate=gate)
            scored.append({**memory, **detail, "layer": LAYER_LOG})

        # ★ 第 ③ 级：向量路 + 关键词路（BM25）**并行**召回，归一后融合。
        #   （2026-10-25 接线；在此之前 `memory/bm25.py` 只有测试在调，
        #     回答路径是纯向量 —— "多级检索"名义五级、实际两级。）
        #
        #   为什么必须有关键词路：本地小模型的中文余弦被压得很扁，
        #   "T710 那个报错"和"今天天气不错"的相似度差不到 0.05，
        #   **字面精确匹配上是无能**。型号、报错码、人名这类词，BM25 一眼就看出来。
        #
        #   为什么保留 `score` 不动、另存 `fused_score`：
        #   `score` 是"相关×近因×重要×门控"的加权分，**置信度分级**拿它跟
        #   0.7 / 0.35 这两个绝对阈值比（agent/graph.py 的 grade_score）。
        #   而融合分是**按各路最高分归一**出来的相对值 —— 它的 top1 恒接近 1.0，
        #   拿去做置信度会变成"永远高置信"。所以：**排序用融合分，置信度仍用加权分**。
        keyword_weight = float(getattr(config, "RETRIEVAL_KEYWORD_WEIGHT", 0.0))
        keyword_scores: dict[str, float] = {}
        if keyword_weight > 0 and scored:
            from memory.bm25 import BM25Index, blend_scores

            keyword_index = BM25Index()
            keyword_index.add_all(candidates)
            keyword_scores = dict(
                keyword_index.search(query, top_k=max(1, len(scored)))
            )
            vector_scores = {str(r.get("id")): float(r["score"]) for r in scored}
            fused = blend_scores(
                vector_scores, keyword_scores, weight=1.0 - keyword_weight
            )
            for record in scored:
                doc_id = str(record.get("id"))
                record["vector_score"] = float(record["score"])
                record["keyword_score"] = float(keyword_scores.get(doc_id, 0.0))
                record["fused_score"] = float(fused.get(doc_id, record["score"]))
        else:
            for record in scored:
                record["vector_score"] = float(record["score"])
                record["keyword_score"] = 0.0
                record["fused_score"] = float(record["score"])

        # 同分时用时间戳兜底，保证排序稳定（否则同分记录的相对顺序随机，测试无法复现）
        scored.sort(
            key=lambda m: (m["fused_score"], m.get("timestamp") or ""),
            reverse=True,
        )
        return scored[:limit]

    def _candidates(self, include_archived: bool) -> list[dict]:
        """取候选集。

        走 query_recent 拿不到全量，所以这里用 count() 当上限拉一次；
        真到几万条时再改成分页或加向量索引（M2 之后的事）。
        """
        total = self.log_store.count()
        if total == 0:
            return []
        rows = self.log_store.query_recent(limit=total)
        if include_archived:
            return rows
        return [r for r in rows if not r.get("archived")]

    def score_table(self, query: str, top_k: int | None = None) -> str:
        """把检索结果排成一张能直接看的表（给验证脚本和人工排查用）。"""
        hits = self.retrieve(query, top_k=top_k)
        if not hits:
            return "（没有命中任何记忆）"
        lines = [
            "  排名  总分     相关    近因    重要   归档  内容",
            "  " + "-" * 74,
        ]
        for i, hit in enumerate(hits, start=1):
            content = (hit.get("content") or "").replace("\n", " ")
            if len(content) > 22:
                content = content[:21] + "…"
            lines.append(
                f"  {i:>3}   {hit['score']:.4f}  {hit['relevance']:.3f}   "
                f"{hit['recency']:.3f}   {hit['importance']:.3f}   "
                f"{int(hit.get('archived', 0))}     {content}"
            )
        return "\n".join(lines)
