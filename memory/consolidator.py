"""巩固编排：「分段 → 提取 → 写入浓缩层 → 标记已巩固」。

规格来源：§4 P3（巩固主流程）+ 附录 I.2（即时巩固）

## 两条提取路径（用户明确选了"窗口内提取"为第一条）

    窗口内提取（本模块的 `consolidate_window`）
        材料 = 一个会话窗口（或其中未巩固的部分）
        特点：**快、便宜、无跨会话依赖** —— 会话结束时就能跑
        为什么先做它：用户原话"窗口内的提取"，而且它不需要等跨会话聚类

    跨会话聚类（后续）
        材料 = 全库里语义相近但**不同会话**的记忆
        特点：能发现"用户反复遇到同一问题"，但要先有足够历史

规格 §5.3 的 L1 是"确定性统计聚合（零 LLM）"。本模块**暂不从 L1 走**
（L1 还没实现），所以产物标 `extraction_path = "L0→L2"` —— **跳层**，如实标注。

## 幂等（鲁棒性要求，见 `鲁棒性设计.md` 第三节）

巩固是后台任务，可能被跑两遍（租约回收 ⇒ 至少一次投递）。所以：

    ① `mark_consolidated` 只标记**没被标记过**的（不会重复计数）
    ② 写入走 `CondensedStore.add_or_merge` —— 查重命中就**合并**，不新建

实测已证明"至少一次投递是真的"（`verify_multiprocess.py` 里 `attempts>1` 出现），
所以这两条不是理论保险。

⚠️ **但 ② 的保证只对"串行重放"成立，对"真并发"不成立**（外部审查 P1-3，我实测复核）：

    `add_or_merge` 是**先查后插**（`dedup_check` 全表扫描 + 逐条余弦 → `add`）。
    8 个线程同时写同一内容 → **实测堆出 6 条重复**，
    6 个线程各自都说"我新建了"。

    这里**没有**改成"不产生重复"，理由（详见 `决策记录.md` 第 27.5 节）：
      · `dedup_check` 判的是**语义**相似度，数据库层**没法**用唯一索引
        表达"语义相同"（P1-2 那套 `dedup_key` + 部分唯一索引在这里用不上）；
      · 要串行化就得锁住**整库**，而查重是 O(N) 全表余弦 —— 代价盖过收益，
        也违反项目经验「别在 SQLite 之上再加锁」。
      · 重复的代价只有"多占一点空间 + 可能多占一个上下文位"：
        **不影响正确性**（P0-3 修完后，重复记录不会伪造独立证据、不会把状态升错）。

    当前状态：**结构性缺陷，但触发不了** ——
    `add_or_merge` 的生产调用方只有本模块，而本模块在生产路径上**还没被装配**
    （`进度台账` T2.8「调度没接上」）。**一旦接上多进程 worker，这条就是真问题。**
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import config
from memory import persona_guard, phenomena


@dataclass(slots=True)
class ConsolidationReport:
    """一次巩固的结果。**给 observability 用**（§7），不是给人看的装饰。"""

    mode: str = ""
    segments: int = 0
    # ★ L1 现象层（2026-10-23）：本次写入/复用的统计条数
    l1_cards: int = 0
    # ★ T2.2：聚类输入的总簇数 / 其中真正跨会话的簇数
    clusters: int = 0
    cross_session_clusters: int = 0
    cards: int = 0
    created: int = 0          # 新建的浓缩记录
    merged: int = 0           # 合并进已有记录的（幂等生效的证据）
    degraded: int = 0         # 降级卡
    skipped_segments: int = 0
    # ★ T2.3（选择性巩固）：低价值被跳过的段数 —— 这些段**没调 LLM、没生成卡**
    low_value_segments: int = 0
    # ★ T2.3：被标归档的原始记录数（= 不再参与检索，但**原文还在**）
    archived: int = 0
    # ★ T2.7：巩固成功后**自动脱钩**的原始记录数（开关 CONSOLIDATE_UNHOOK_ENABLED）
    unhooked: int = 0
    llm_calls: int = 0
    cache_hits: int = 0
    marked: int = 0           # 被标记为已巩固的原始记录数
    # 本次新造的原理名（**没命中主清单**）→ 该进 `原理清单.md` 的待确认区
    new_principles: list[str] = field(default_factory=list)
    # ★ P1-11：这些候选**真正落库**的数量（新建 + 累加）。
    #   与 `new_principles` 的区别：后者是"本次见到几个新名字"（内存计数），
    #   这里是"治理闭环里记下了几笔"（持久化）。
    candidates_created: int = 0
    candidates_updated: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def lines(self) -> list[str]:
        out = [
            f"巩固（{self.mode}）：{self.segments} 段 → {self.cards} 张卡",
            (f"  ★ 聚类：共 {self.clusters} 簇，其中跨会话 {self.cross_session_clusters} 簇"
             if self.clusters else ""),
            f"  新建 {self.created}｜合并 {self.merged}｜降级 {self.degraded}"
            f"｜跳过 {self.skipped_segments} 段",
            f"  LLM 调用 {self.llm_calls} 次（缓存命中 {self.cache_hits} 次）",
            f"  标记已巩固 {self.marked} 条原始记录",
            (f"  ★ 巩固后脱钩：{self.unhooked} 条原始记录不再参与常规检索"
             if self.unhooked else ""),
            f"  ★ 选择性巩固：跳过低价值 {self.low_value_segments} 段"
            f"（归档 {self.archived} 条原始记录，原文仍在）",
            (f"  ★ L1 现象：写入/复用 {self.l1_cards} 条统计（零 LLM）"
             if self.l1_cards else ""),
        ]
        if self.new_principles:
            uniq = sorted(set(self.new_principles))
            out.append(
                f"  ⚠️ 新造原理 {len(uniq)} 个（未命中主清单，**待人工确认**）：{uniq}"
            )
        # ★ P1-11：说清"有没有真的记进候选表" ——
        #   旧版本只打印名字，跑完就丢，所以"待人工确认"那套治理闭环并不存在。
        if self.candidates_created or self.candidates_updated:
            out.append(
                f"  原理候选已落库：新建 {self.candidates_created}｜"
                f"累加已有 {self.candidates_updated}（见 PrincipleCandidateStore.pending()）"
            )
        if self.errors:
            out.append(f"  ⚠️ 错误 {len(self.errors)} 条：{self.errors[:3]}")
        return out

    def summary(self) -> str:
        return "\n".join(self.lines())


class Consolidator:
    """巩固编排器。持有四个零件，不重复实现它们的机制。"""

    def __init__(
        self,
        *,
        log_store,
        condensed_store,
        embedder,
        llm_client,
        cache=None,
        segmenter=None,
        extractor=None,
        candidate_store=None,
    ) -> None:
        self.log_store = log_store
        self.condensed_store = condensed_store
        self.embedder = embedder
        self.llm_client = llm_client
        self.cache = cache
        # ★ P1-11：原理候选的**持久化去处**。
        #
        # ⚠️ 不传时按 `log_store` 的库路径**自动建一个** —— 因为
        #    "候选只在内存里渲染、跑完就丢"正是 P1-11 那个缺陷，
        #    如果默认不建，调用方忘了传就又退回去了。
        #    （生产装配在 `ScmlMind`；这里兜底是为了"任何人 new 一个 Consolidator
        #      都能得到治理闭环"，而不是靠调用方记得。）
        if candidate_store is None:
            from store.principle_store import PrincipleCandidateStore

            db_path = getattr(log_store, "db_path", None)
            candidate_store = (
                PrincipleCandidateStore(db_path) if db_path
                else PrincipleCandidateStore()
            )
        self.candidate_store = candidate_store
        # 允许注入，方便测试与替换（设计原则 8：分层解耦）
        from memory import card_extractor, segmenter as segmenter_mod

        self.segmenter = segmenter or segmenter_mod
        self.extractor = extractor or card_extractor

    # ------------------------------------------------------------ 取材料
    def _pending(self, session_id: str | None = None, limit: int = 200) -> list[dict]:
        """取**还没巩固过**的原始记录（按时间升序）。

        ⚠️ 必须过滤 `consolidated`，否则每跑一次都会把全库重提一遍 —— 白花钱且会堆重复。
        `archived` 的也要包含进来：归档是"检索时默认不参与"，
        但它**可能还没巩固过**，漏了它就永远沉淀不下来。
        """
        records = (
            self.log_store.query_by_session(session_id, limit)
            if session_id else self.log_store.query_recent(limit)
        )
        pending = []
        for record in records:
            if record.get("consolidated"):
                continue
            if str(record.get("type") or "") == "seed":
                continue        # 种子记忆不是"对话产生的"，不参与巩固
            meta = record.get("meta")
            disposition = (
                meta.get("consolidation_disposition")
                if isinstance(meta, dict) else None
            )
            if disposition in {"rejected_low_value", "skipped_low_value"}:
                # T2.3 已经处置过（归档但没提取）；不要每次定时巩固再扫一遍。
                # 用独立字段，不复用 archived/consolidated（审计 2026-10-20）。
                continue
            pending.append(record)
        # 按时间升序（分段依赖顺序）
        pending.sort(key=lambda r: str(r.get("timestamp") or ""))
        return pending

    def _write_l1(
        self, pending: list[dict], report: ConsolidationReport, *, write: bool = True
    ) -> tuple[dict[str, str], dict[str, str]]:
        """按 session 算 L1 统计并落库；返回 `(session→统计正文, session→L1 id)`。

        零 LLM。L1 **不是**摘要：只写可数的统计，source_refs 指回 L0。
        """
        from store.condensed_store import DOMAIN_L1_STAT

        if not getattr(config, "L1_ENABLED", True):
            return {}, {}
        if self.condensed_store is None:
            return {}, {}

        by_session: dict[str, list[dict]] = {}
        for record in pending:
            sid = str(record.get("session_id") or "")
            if sid:
                by_session.setdefault(sid, []).append(record)

        blocks: dict[str, str] = {}
        ids: dict[str, str] = {}
        for sid, records in by_session.items():
            stats = phenomena.build_l1_stats(records, session_id=sid)
            if stats is None:
                continue
            cid = phenomena.l1_id(stats)
            embedding = (
                list(self.embedder.embed(stats.content)) if self.embedder else None
            )
            try:
                if write:
                    self.condensed_store.add(
                        stats.content,
                        embedding,
                        stats.record_ids,
                        type="summary",
                        domain=DOMAIN_L1_STAT,
                        importance=0.35,
                        extraction_path=phenomena.L1_EXTRACTION_PATH,
                        status="established",
                        evidence_level="confirmed",
                        meta=stats.meta,
                        condensed_id=cid,
                    )
            except ValueError:
                # 确定性 id 已存在：重放/重复巩固，不新建（幂等）。
                pass
            blocks[sid] = stats.content
            ids[sid] = cid
            if write:
                report.l1_cards += 1
        return blocks, ids

    # ------------------------------------------------------------ 主流程
    def consolidate_window(
        self,
        session_id: str,
        *,
        mark: bool = True,
        limit: int = 200,
    ) -> ConsolidationReport:
        """**窗口内提取**：把一个会话里未巩固的记录提炼成经验卡。

        `mark=True` 时把**处理成功**的原始记录标为已巩固（幂等前提）。

        `mark=False` = **dry-run（只看不落库）**：
        跑完整的提取流程、报告"会写出什么"，但**不写浓缩层、也不标原始记录**。
        （这条语义是 P0-4 修的：旧 docstring 就写着"只看不落库"，
        但实测**仍然写了浓缩层** —— 文档与行为不一致。）

        dry-run 为什么保留"会写什么"的统计：
        只看不落库如果连 `created` / `merged` 都不报，那就只是空跑一遍白花钱，
        调试时看不出任何东西。所以这里仍然做**查重判断**（只读），
        把结果如实记进 report，只是不落盘。
        """
        report = ConsolidationReport(mode=f"窗口内提取({session_id})")
        pending = self._pending(session_id, limit)
        if not pending:
            return report

        l1_blocks, l1_ids = self._write_l1(pending, report, write=mark)
        return self._run(
            pending, report, mark=mark, l1_blocks=l1_blocks, l1_ids=l1_ids
        )

    def consolidate_recent(self, *, mark: bool = True, limit: int = 200) -> ConsolidationReport:
        """跨会话的"近期未巩固"提取（**不是聚类**，只是把最近的材料统一处理）。

        真正的跨会话聚类还没做 —— 那个要按语义把**不同会话**的相似记忆聚成簇。
        这里只是"手工触发一次全量巩固"。
        """
        report = ConsolidationReport(mode="近期未巩固")
        pending = self._pending(None, limit)
        if not pending:
            return report
        l1_blocks, l1_ids = self._write_l1(pending, report, write=mark)
        return self._run(
            pending, report, mark=mark, l1_blocks=l1_blocks, l1_ids=l1_ids
        )

    def consolidate_cross_session(
        self,
        *,
        mark: bool = True,
        limit: int = 200,
        backend: str = "auto",
    ) -> ConsolidationReport:
        """T2.2：先按 embedding 把**不同会话**的未巩固记录聚成簇，再按簇提取。

        与 `consolidate_recent` 的区别：
        - `consolidate_recent` 把最近材料统一按**会话内时间分段**处理；
        - 本方法**不看会话边界**，只看语义相似度，所以能把
          "A 会话说'某门课不会'、B 会话说'某门课还是不行'"聚到一起。

        ⚠️ 只处理**跨会话簇**（至少 2 个不同 session）。
        单个会话内的簇不在这里处理 —— 那仍归 `consolidate_window`，
        避免同一条材料被两条路径重复消费。
        """
        if not config.CONSOLIDATE_CLUSTER_ENABLED:
            return ConsolidationReport(
                mode="跨会话聚类", errors=["跨会话聚类已关闭"]
            )
        from memory import clustering

        report = ConsolidationReport(mode="跨会话聚类")
        pending = self._pending(None, limit)
        if not pending:
            return report

        clusters = clustering.cluster_records(
            pending, self.embedder, backend=backend
        )
        report.clusters = len(clusters)
        selected = clustering.cross_session_clusters(clusters)
        report.cross_session_clusters = len(selected)
        if not selected:
            return report
        # 和窗口内提取共用同一个"单轮最多几段"上限，避免一次聚类把成本打爆
        selected = selected[: config.CONSOLIDATE_MAX_SEGMENTS]
        return self._run(pending, report, mark=mark, materials=selected)

    # ------------------------------------------------------------ 内部
    def _run(
        self,
        pending: list[dict],
        report: ConsolidationReport,
        *,
        mark: bool,
        materials: list | None = None,
        l1_blocks: dict[str, str] | None = None,
        l1_ids: dict[str, str] | None = None,
    ) -> ConsolidationReport:
        # ① 取材料：
        #    · 默认 = 按会话内时间线分段（窗口内提取）
        #    · materials 传入 = 聚类/调用方已经分好组（T2.2）
        if materials is not None:
            workable = list(materials)
            report.segments = len(workable)
        else:
            segments = self.segmenter.segment_records(pending, self.embedder)
            # 只处理**够长**的段：太短的段提不出经验，调 LLM 是浪费
            workable = [
                s for s in segments
                if len(" ".join(s.texts())) >= config.EXTRACT_MIN_CHARS
            ]
            report.skipped_segments = len(segments) - len(workable)
            # 截断到上限。**超出上限的段这轮根本没被处理** → 它们的材料绝不能被标记
            workable = workable[: config.CONSOLIDATE_MAX_SEGMENTS]
            report.segments = len(workable)

        # ★ 只有**真正处理成功**的段，其原始记录才允许被标成已巩固。
        #
        # ⚠️ 这里修的是外部审查的 P0-2（我复核成立，反例测试在
        #    `verify_consolidation.py` 第 9 节）。旧代码是：
        #
        #        for segment in workable:
        #            try: ... except: continue      # 失败只跳过
        #        if mark:
        #            ids = [所有 pending]            # ← 却把**全部**标掉
        #
        #    后果：提取失败/太短/超上限/写库失败的材料**全被标成已巩固**，
        #    而 `_pending()` 会过滤掉 `consolidated` 的记录
        #    → **这些材料以后永远不会再被巩固 = 永久丢失**（静默，且不报错）。
        #
        #    实测（反例测试）：5 条材料里 1 条成功，却标记了 5 条，
        #    下一轮 `_pending()` 取到 **0 条**。
        succeeded_ids: set[str] = set()

        for segment in workable:
            material = segment.records

            # ★ T2.3 选择性巩固：**低价值段不巩固、不调 LLM、标归档**。
            #
            # 这是 M2 验收第 4 条（"低重要性簇被丢弃"）的落点，
            # 也是"选择性巩固"这个卖点第一次真的存在于代码里 ——
            # 在此之前，判据只有"段够长"（`EXTRACT_MIN_CHARS`），**没有价值判断**。
            #
            # ⚠️ **保护条款（很重要）**：如果这段里**所有记录的 importance 都是 0**，
            #    说明它们**根本没被打过分**（不是"分很低"）。
            #    而 `_segment_importance` 取 `max(values)`，全 0 时返回 0.0 ——
            #    不加这层保护就会**把没打分的数据静默归档**，比不筛更糟。
            if config.CONSOLIDATE_MIN_CONTENT_SCORE > 0:
                values = [float(r.get("importance") or 0.0) for r in material]
                scored = any(v > 0 for v in values)
                content_score = _segment_content_score(material)
                if scored and content_score < config.CONSOLIDATE_MIN_CONTENT_SCORE:
                    if mark:
                        # 标归档 = **不参与检索**，但原文一直在（不是删除）。
                        # 用户："会话内压缩只会由长期记忆兜底" —— 同一个道理。
                        ids = [str(r.get("id")) for r in material if r.get("id")]
                        archived = self.log_store.mark_archived(ids)
                        report.archived += archived
                        # T2.3 独立处置状态：不要把"归档"当成"已处置"。
                        # 不写这个，下一轮 _pending() 还会把它们捞出来重扫。
                        try:
                            self.log_store.mark_disposition(
                                ids, "rejected_low_value"
                            )
                        except AttributeError:
                            # 兼容旧 LogStore / 测试替身；不应在生产发生
                            pass
                    report.low_value_segments += 1
                    continue

            # L1 统计只对"这一段材料涉及的 session"注入；不把别的会话的
            # 统计硬塞进来（那会让 L2 误以为这是当前对话的规律）。
            sessions = {
                str(r.get("session_id") or "") for r in material
                if r.get("session_id")
            }
            l1_block = "\n\n".join(
                (l1_blocks or {})[sid] for sid in sorted(sessions)
                if sid in (l1_blocks or {})
            )
            l1_refs = [
                (l1_ids or {})[sid] for sid in sorted(sessions)
                if sid in (l1_ids or {})
            ]
            try:
                if l1_block:
                    cards, stats = self.extractor.extract_cards(
                        material, self.llm_client, from_level="L0→L1",
                        cache=self.cache, l1_block=l1_block,
                        l1_ids=l1_refs,
                    )
                else:
                    cards, stats = self.extractor.extract_cards(
                        material, self.llm_client, from_level="L0", cache=self.cache,
                    )
            except TypeError:
                # 兼容旧 extractor 替身（没有 l1_block 参数）；生产实现有。
                cards, stats = self.extractor.extract_cards(
                    material, self.llm_client, from_level="L0", cache=self.cache,
                )
            except Exception as exc:      # noqa: BLE001 —— 一段失败不能毁掉整次巩固
                report.errors.append(f"段 {segment.index}: {type(exc).__name__}: {exc}")
                continue

            if stats.get("called_llm"):
                report.llm_calls += 1
            if stats.get("cache_hit"):
                report.cache_hits += 1
            # 新造的原理名要汇总上报 —— 它是"待人工确认"的候选，
            # 不该只躺在日志里（那样就等于没人看得见）。
            new_ones = stats.get("new_principles") or []
            report.new_principles.extend(new_ones)
            # ★ P1-11：**落库**。旧版本只往 report 里塞名字，跑完就丢 ——
            #    于是"同一个原理名反复被提出来"这件事**没人看得见**，
            #    "待人工确认"那套治理闭环并不存在（外部审查 P1-11）。
            #
            #    落库之后 `occurrences` 就是"该不该收编"的依据：
            #    出现 1 次可能只是措辞随意，反复出现才说明它是个真模式。
            #    审核仍然由人做（`approve` / `reject`），本模块**不自动收编** ——
            #    分组键一漂，`by_principle` 的等价类就悄悄断裂（不报错）。
            for name in new_ones:
                try:
                    _cid, _occ, created = self.candidate_store.propose(
                        name,
                        example_summary=segment.texts()[0] if segment.texts() else None,
                    )
                except Exception as exc:      # noqa: BLE001 —— 候选登记失败不该毁掉整次巩固
                    report.errors.append(
                        f"原理候选登记失败（{name}）: {type(exc).__name__}: {exc}")
                    continue
                if created:
                    report.candidates_created += 1
                else:
                    report.candidates_updated += 1

            usable = [card for card in cards if not card.is_empty]
            if not usable:
                # 提取成功但**一张有用的卡都没有**（全是空卡）。
                #
                # 这里**故意不标记**，理由：
                #   · 标记 = "这段材料已经沉淀过了" —— 但它什么都没沉淀出来。
                #     万一真实原因是 LLM 这次抽风返回空，标记就把它永久丢了。
                #   · 不标记的代价只是"下次再调一次 LLM"（有缓存兜着，且段数有上限）。
                # 按项目准则「不许静默失败」：宁可重跑，不许静默丢材料。
                #
                # dry-run 时不报这条 —— 它本来就是"什么都不落库"，
                # 报成错误会让调试者以为出问题了。
                if mark:
                    report.errors.append(
                        f"段 {segment.index}: 提取成功但产出 0 张有效卡"
                        f"（材料未标记，下轮可重试）"
                    )
                continue

            # 写浓缩层。⚠️ 一张卡写失败 → **整段不标记**。
            # 因为"部分成功"最危险：浓缩层里只有半段结论，原始记录却被标掉，
            # 剩下的材料再也回不来了。
            write_failed = False
            for card in usable:
                try:
                    if not mark:
                        # ★ dry-run：只做**只读**的查重判断，把"会新建还是合并"如实报出来，
                        #   但不写库、不改任何状态（P0-4）。
                        embedding = self.embedder.embed(card.full_text())
                        existing = (
                            self.condensed_store.dedup_check(embedding) if embedding else None
                        )
                        if existing:
                            report.merged += 1
                        else:
                            report.created += 1
                        report.cards += 1
                        if card.degraded:
                            report.degraded += 1
                        continue
                    _, created = self.condensed_store.add_or_merge(
                        card.as_summary(),
                        self.embedder.embed(card.full_text()),
                        card.source_refs,
                        type="summary",
                        domain=_dominant_domain(material),
                        importance=_segment_importance(material),
                        principle=card.principle or None,
                        extraction_path=card.extraction_path,
                        status="provisional",       # 一次观察 = 假设（见 经验学习速度与三态.md）
                        evidence_level="hypothesis",
                        # ⚠️ 用**来源条数**而不是写死 1 —— 与 `merge_sources` 的
                        #    "observations = 独立来源条数"保持同一个定义。
                        #    写死 1 也能跑通（合并时会重算），但两种定义并存迟早会漂移。
                        observations=max(1, len(card.source_refs)),
                        # ★ 2026-10-27 人格漂移护栏：卡里如果在写"助手自己的风格"，
                        #   打标记 → 检索时降权（RETRIEVAL_STYLE_CARD_WEIGHT）。
                        #   提示词已经禁止，但实测模型会漏，所以在数据上再兜一层。
                        meta=persona_guard.flag_meta(card.to_meta(), card.full_text()),
                    )
                except Exception as exc:      # noqa: BLE001
                    report.errors.append(f"写入失败: {type(exc).__name__}: {exc}")
                    write_failed = True
                    continue
                # 计数放在**写成功之后** —— 写失败的不算"产出"
                report.cards += 1
                if card.degraded:
                    report.degraded += 1
                if created:
                    report.created += 1
                else:
                    report.merged += 1

            # dry-run 不写库 → 当然也不该标记（标记代表"真的处理过了"）
            if mark and not write_failed:
                succeeded_ids.update(segment.ids())

        # ② 标记已巩固（**幂等**：只标记还没标记的，且只标记**成功的**）
        if mark and succeeded_ids:
            report.marked = self.log_store.mark_consolidated(sorted(succeeded_ids))

        # ★ T2.7 巩固后脱钩：成功的段，原始记录**不再参与常规检索**。
        #
        # 为什么只脱钩 succeeded_ids（不是全部 pending）：
        # 失败/被跳过/超上限的材料**绝不能脱钩** —— 否则它们既没变成摘要、
        # 又不在检索里，等于**永久消失**（这正是 P0-2 那个缺陷的形态）。
        #
        # mark_archived 自带 	ype='seed' 守卫，种子记忆不会被归档。
        if mark and config.CONSOLIDATE_UNHOOK_ENABLED and succeeded_ids:
            report.unhooked = self.log_store.mark_archived(sorted(succeeded_ids))

        return report


def _dominant_domain(material: list[dict]) -> str | None:
    """取这段材料里**出现最多的领域**。缺 domain 的记录不参与投票。

    为什么用众数而不是第一条：一段里可能混着几条没打标签的，
    取众数更稳（第一条可能是 None）。
    """
    counts: dict[str, int] = {}
    for record in material:
        domain = record.get("domain")
        if domain:
            counts[str(domain)] = counts.get(str(domain), 0) + 1
    if not counts:
        return None
    return max(counts.items(), key=lambda kv: (kv[1], kv[0]))[0]


def _segment_importance(material: list[dict]) -> float:
    """段的重要性 = 段内最大值。

    为什么取最大而不是平均：一段里只要有一条重要记忆，整段就值得被重视
    —— 平均会被一堆闲聊条目拉低，导致"夹杂着重要内容的段"被埋掉。
    """
    values = [float(r.get("importance") or 0.0) for r in material]
    return max(values) if values else 0.5


def _segment_content_score(material: list[dict]) -> float:
    """段内**去掉长度项之后**的最高内容分（T2.3 选择性巩固用）。

    ## 为什么不能用 `_segment_importance`

    `RuleImportanceScorer` 的**长度项权重 0.30**，`min(1.0, len/60)` 意味着
    **40 字就白拿 0.20**。实测：纯寒暄"嗯。对。是的。……"凑到 39 字，
    总分 0.195 —— **用总分判断"低价值"会被长度骗过去**（门槛 0.15 一个都挡不住）。

    所以这里把长度项**摘掉**，只看剩下的内容信号。实测区分度很好：

        纯寒暄（40/60/72 字）  0.000
        中价值（准备考试）      0.200
        高价值决策             0.500
        高价值纠错             0.450

    取 `max` 而不是平均，理由同 `_segment_importance`：段里有一条有内容就够了。
    """
    from memory.memory_stream import RuleImportanceScorer, SIGNAL_WEIGHTS

    scorer = RuleImportanceScorer()
    best = 0.0
    for record in material:
        text = str(record.get("content") or "")
        if not text:
            continue
        total, hits = scorer.score_with_hits(text)
        content_part = total - SIGNAL_WEIGHTS["length"] * hits["length"]
        best = max(best, content_part)
    return best
