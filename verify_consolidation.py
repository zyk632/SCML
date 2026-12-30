"""验收：摘要卡提取 + 巩固编排（L2 的生产端）。

对应用户 2026-10-14 的要求与规格：
    §5.3  L2 = "模式/策略/教训（**场景→行动→结果卡片**）"
    §C.8  跳层产物必须标注 `extraction_path`
    设计原则 7：**LLM 只用于疑点，且必须有确定性回落**

要验的七件事：
    ① 解析：标记缺失也能部分恢复；坏行被忽略不抛异常
    ② 卡片形状：场景/行动/结果/原理四样齐全
    ③ **降级路径永不静默失败**（LLM 异常 / 输出跑偏 / 材料太碎）
    ④ 降级卡**不编造**（用原话截断，每个字都真）
    ⑤ `extraction_path` 如实标注（跳层 vs 逐级）
    ⑥ 巩固端到端：原始记录 → 浓缩层，且 `principle` 真的被生产出来了
    ⑦ **幂等**：同一批材料跑两遍不产生重复记忆

直接跑：  python verify_consolidation.py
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

RESULT_MARKER = "SCML-VERIFY"

# 故障注入：只给 tools/gate_selfcheck_consolidation.py 用（CODING_STANDARDS §六.6）。
_INJECTIONS = {
    "no_marker_fallback": lambda: _inject_no_marker_fallback(),
    "no_degrade": lambda: _inject_no_degrade(),
    "no_dedup_on_write": lambda: _inject_no_dedup_on_write(),
    "no_consolidated_filter": lambda: _inject_no_consolidated_filter(),
    # ★ P0-2 的两个注入（证明第 9 / 9b 节的断言真的会红）
    "mark_all_pending": lambda: _inject_mark_all_pending(),
    "mark_on_write_failure": lambda: _inject_extra_mark_on_write_failure(),
    # ★ P0-4 后半：dry-run 仍然写库
    "dryrun_still_writes": lambda: _inject_dryrun_still_writes(),
    # ★ P1-11：原理候选不落库（只往 report 里塞名字）
    "candidates_not_persisted": lambda: _inject_candidates_not_persisted(),
    # ★ T2.3 选择性巩固（M2 验收第 4 条）
    "no_low_value_gate": lambda: _inject_no_low_value_gate(),
    "archive_unscored": lambda: _inject_archive_unscored(),
    "no_unarchive": lambda: _inject_no_unarchive(),
    "no_unhook": lambda: _inject_no_unhook(),
    "drilldown_excludes_archived": lambda: _inject_drilldown_excludes_archived(),
    "no_cross_session_cluster": lambda: _inject_no_cross_session_cluster(),
    "low_value_rescan": lambda: _inject_low_value_rescan(),
}


def _inject_low_value_rescan() -> None:
    """低价值只标 archived、不标已处置 → 定时巩固永久重扫。"""
    from store.log_store import LogStore

    LogStore.mark_disposition = lambda self, ids, disposition: 0


def _inject_no_cross_session_cluster() -> None:
    """跨会话筛选永远返回空 → 聚类模块"看起来在跑"，但从不产出。"""
    from memory import clustering

    clustering.cross_session_clusters = lambda clusters, **kwargs: []


def _inject_no_low_value_gate() -> None:
    """关掉选择性巩固门槛 → 低价值段照样调 LLM、照样生成卡。

    ⚠️ **不要改 config**。第一版就是 _cfg.CONSOLIDATE_MIN_CONTENT_SCORE = 0，
    结果**注入没生效** —— 因为测试文件第 11 节自己要把它设成 0.10，**覆盖了注入**。

    改**函数**才行：让内容分恒为极大值，于是低价值永远判不出来。
    （这是一类教训：**测试代码显式设 config，会覆盖改 config 的注入**。）
    """
    from memory import consolidator as _c

    _c._segment_content_score = lambda material: 999.0


def _inject_archive_unscored() -> None:
    """把"内容分"一律当 0 → **没打过分/低价值**的都会被归档。

    ⚠️ 这个注入打的是**保护条款**：`_segment_content_score` 直接返回 0，
    于是 `scored` 那层判断成了唯一的守门人。如果保护条款被删掉，
    "没打分的记录不许归档"就会红。
    """
    from memory import consolidator as _c

    _c._segment_content_score = lambda material: 0.0


def _inject_no_unarchive() -> None:
    """`unarchive` 无效 → 误判之后救不回来（不可逆）。"""
    from store import log_store as _ls

    _ls.LogStore.unarchive = lambda self, ids: 0


def _inject_candidates_not_persisted() -> None:
    """复现 P1-11：候选**只在内存里渲染**、不落库。

    外部审查提出、我复核成立。注入方式是**去掉落库那一段循环**，
    恢复旧行为（只 `report.new_principles.extend(...)`）——
    如果第 10 节的断言是假绿，这个注入就抓不住。
    """
    from memory import consolidator as co

    original_get = co.Consolidator._run

    def patched(self, pending, report, *, mark):
        # 把候选表换成一个"什么都不记"的假对象 —— 效果等同旧行为：
        # 名字进了 report，但治理闭环里什么都没有。
        class _BlackHole:
            def propose(self, *a, **k):
                raise AssertionError("不该被调用")

        saved = self.candidate_store

        class _Noop:
            def propose(self, name, **kw):
                return ("noop", 1, True)

        self.candidate_store = _Noop()
        try:
            report_out = original_get(self, pending, report, mark=mark)
            # 落库那段的 `candidates_*` 计数是在 `_run` 里加的，
            # 换个 noop 之后计数照加，但**库里什么都没有** —— 正是旧行为的后果。
            # 为了让断言真的能红，这里把计数也抹掉（旧版本连计数都没有）。
            report_out.candidates_created = 0
            report_out.candidates_updated = 0
        finally:
            self.candidate_store = saved
        return report_out

    co.Consolidator._run = patched


def _inject_dryrun_still_writes() -> None:
    """复现 P0-4 后半：`mark=False` 时**仍然写浓缩层**（"dry-run"名不副实）。

    外部审查抓出、我复核成立。注入方式是让 dry-run 分支直接走真写入 ——
    如果第 9c 节的断言是假绿，这个注入就抓不住。
    """
    from memory import consolidator as co

    original = co.Consolidator._run

    def patched(self, pending, report, *, mark):
        # 先按真 dry-run 跑一遍（拿到 report）
        report_out = original(self, pending, report, mark=False)
        # 再把浓缩层"照常写一遍" —— 模拟旧行为：dry-run 也有真实副作用
        if not mark:
            import config as _cfg
            # ⚠️ 这两个是 consolidator 的模块级私有函数，必须**显式导入**。
            #    第一版我直接写 `_dominant_domain(...)`，注入自己 NameError 崩掉 ——
            #    自检虽然报了"抓住了"，但那是**崩掉**而不是"断言失败"，
            #    验不到"dry-run 写了库"这件事本身。模拟旧行为就要真的把库写进去。
            from memory.consolidator import _dominant_domain, _segment_importance

            segments = self.segmenter.segment_records(pending, self.embedder)
            for seg in segments:
                if len(" ".join(seg.texts())) < _cfg.EXTRACT_MIN_CHARS:
                    continue
                try:
                    cards, _stats = self.extractor.extract_cards(
                        seg.records, self.llm_client, from_level="L0", cache=self.cache)
                except Exception:      # noqa: BLE001
                    continue
                for card in cards:
                    if card.is_empty:
                        continue
                    self.condensed_store.add_or_merge(
                        card.as_summary(), self.embedder.embed(card.full_text()),
                        card.source_refs, type="summary",
                        domain=_dominant_domain(seg.records),
                        importance=_segment_importance(seg.records),
                        principle=card.principle or None,
                        extraction_path=card.extraction_path,
                        status="provisional", evidence_level="hypothesis",
                        observations=1, meta=card.to_meta(),
                    )
        return report_out

    co.Consolidator._run = patched


def _inject_no_marker_fallback() -> None:
    """解析时**只认分隔标记** —— 模型忘写标记就整批白跑、直接降级。"""
    import re

    from memory import card_extractor as ce

    field_pattern = re.compile(r"^\s*(?P<label>场景|行动|结果|原理)\s*[:：]\s*(?P<value>.*)$")

    def patched(text: str) -> list:
        cards: list = []
        if not text or ce.MARK_START not in text:
            return cards          # ← 没有标记就一个都不解析（第一版行为）
        for chunk in text.split(ce.MARK_START)[1:]:
            block = chunk.split(ce.MARK_END)[0]
            card = ce.Card(raw=block.strip())
            for line in block.splitlines():
                match = field_pattern.match(line)
                if not match:
                    continue
                value = match.group("value").strip()
                if not value:
                    continue
                if match.group("label") == "场景":
                    card.scenario = value
                elif match.group("label") == "行动":
                    card.action = value
                elif match.group("label") == "结果":
                    card.result = value
                elif match.group("label") == "原理":
                    card.principle = value
            if not card.is_empty:
                cards.append(card)
        return cards

    ce.parse_cards = patched


def _inject_no_degrade() -> None:
    """LLM 失败时**不产降级卡，直接返回空** —— 材料被静默丢掉。"""
    from memory import card_extractor as ce

    original = ce.extract_cards

    def patched(material, llm_client, **kwargs):
        cards, stats = original(material, llm_client, **kwargs)
        if cards and cards[0].degraded:
            stats = dict(stats)
            stats["degraded"] = True
            return [], stats      # ← 降级卡被丢掉
        return cards, stats

    ce.extract_cards = patched


def _inject_no_dedup_on_write() -> None:
    """写入不查重 —— 任务重跑就会堆出重复记忆。"""
    from store import condensed_store as cs

    def patched(self, summary, embedding=None, source_refs=None, **kwargs):
        new_id = self.add(summary, embedding, source_refs, **kwargs)
        return new_id, True       # ← 永远说"新建"，不走查重

    cs.CondensedStore.add_or_merge = patched


def _inject_no_consolidated_filter() -> None:
    """取材料时不过滤 `consolidated` —— 每次巩固都把全库重提一遍。"""
    from memory import consolidator as co

    def patched(self, session_id=None, limit=200):
        records = (
            self.log_store.query_by_session(session_id, limit)
            if session_id else self.log_store.query_recent(limit)
        )
        pending = [r for r in records if str(r.get("type") or "") != "seed"]
        pending.sort(key=lambda r: str(r.get("timestamp") or ""))
        return pending            # ← 不过滤 consolidated

    co.Consolidator._pending = patched


def _inject_mark_all_pending() -> None:
    """复现 P0-2：循环后把**全部 pending** 标成已巩固（而不是只标成功段的）。

    这是外部审查抓出的真缺陷（我复核成立）。注入方式是**把标记那一步换回旧行为**
    （`mark_consolidated(全部 pending)`）——
    如果第 9 节的断言是假绿，这个注入就抓不住。
    """
    from memory import consolidator as co

    original = co.Consolidator._run

    def patched(self, pending, report, *, mark):
        report_out = original(self, pending, report, mark=False)   # 先按新逻辑跑
        if mark:
            ids = [str(r.get("id")) for r in pending if r.get("id")]
            report_out.marked = self.log_store.mark_consolidated(ids)   # ← 旧行为
        return report_out

    co.Consolidator._run = patched


def _inject_extra_mark_on_write_failure() -> None:
    """写库失败的段**也**被标记 —— 模拟"不看 write_failed 就标记"。

    与上面那个的区别：上面是"标记全部 pending"，这个是
    "**少标一条**"（放行"太短被跳过"那条），专门打 `write_failed` 这个判据，
    好让两条断言各自能被独立证伪。
    """
    from memory import consolidator as co

    original = co.Consolidator._run

    def patched(self, pending, report, *, mark):
        report_out = original(self, pending, report, mark=False)
        if mark:
            ids = [str(r.get("id")) for r in pending if r.get("id")]
            # 只放行第一条（那个"太短"的段），其余全标 —— 于是写库失败那条会被误标
            report_out.marked = self.log_store.mark_consolidated(
                ids[1:] if len(ids) > 1 else ids
            )
        return report_out

    co.Consolidator._run = patched


def _inject_no_unhook() -> None:
    """脱钩**不生效** → 巩固完原文照样参与检索（摘要和原文双重占位）。

    ⚠️ 同上：不能改 CONSOLIDATE_UNHOOK_ENABLED，测试第 12 节会切这个开关。
    改**函数**：让 mark_archived 什么都不做。
    （副作用：T2.3 的低价值被归档也会红 —— 那正好说明注入打在了同一个地方。）
    """
    from store import log_store as _ls

    _ls.LogStore.mark_archived = lambda self, ids: 0


def _inject_drilldown_excludes_archived() -> None:
    """下钻时**不含归档** → 脱钩之后再也翻不回原话。

    ⚠️ 这个注入打的是 T2.6 和 T2.7 的耦合点：
       脱钩敢做，唯一理由就是还能翻回原话。断了下钻，脱钩就变成销毁。
    """
    from memory import retrieval as _r
    _orig = _r.Retriever.retrieve

    def patched(self, query, top_k=None, include_archived=None, **kw):
        return _orig(self, query, top_k=top_k, include_archived=False, **kw)

    _r.Retriever.retrieve = patched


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

TMP_DIR = Path(tempfile.gettempdir()) / "scml_consolidation_check"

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


def _raises(fn) -> bool:
    """调用 fn，抛异常返回 True（用于验"非法输入要报错"）。"""
    try:
        fn()
    except Exception:
        return True
    return False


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


# ------------------------------------------------------------------ 测试替身

GOOD_OUTPUT = """<<<卡片开始>>>
场景：面对一个直接解不出来的微分方程
行动：不要正面死磕，改用换元把它化成标准形式
结果：变成标准方程后就能套公式解出来
原理：扬长避短
<<<卡片结束>>>
<<<卡片开始>>>
场景：考试时遇到一道很难的题
行动：先跳过去做会做的，最后再回来处理
结果：把能拿的分都拿到了
原理：扬长避短
<<<卡片结束>>>"""

NO_MARKER_OUTPUT = """场景：面对强敌正面打不过
行动：先避开，等对方疲乏了再出击
结果：以较小的代价取胜
原理：扬长避短"""

GARBAGE_OUTPUT = "我觉得这段材料挺有意思的，讲了一个关于学习方法的事情，具体就不展开了。"


class StubLLM:
    """按"第几次被调用"返回预设输出 —— **确定、离线、零成本**。

    为什么不用 `MockClient`：它是固定的回显行为，没法测"重试"和"输出跑偏"。
    验收要能精确控制"LLM 这一次会返回什么"。
    """

    def __init__(self, outputs: list[str], *, raise_on: set[int] | None = None) -> None:
        self.outputs = list(outputs)
        self.raise_on = raise_on or set()
        self.calls = 0
        self.model = "stub"

    def complete(self, prompt: str, *, system: str | None = None) -> str:
        self.calls += 1
        if self.calls in self.raise_on:
            raise RuntimeError("模拟 LLM 故障")
        index = min(self.calls - 1, len(self.outputs) - 1)
        return self.outputs[index]

    def chat(self, messages, **kwargs):
        raise NotImplementedError


def main() -> int:
    reset_tmp()

    import config
    from embedding import MockEmbedder
    from memory import card_extractor as ce
    from memory.consolidator import Consolidator
    from memory.memory_stream import MemoryStream
    from store.condensed_store import CondensedStore
    from store.log_store import LogStore

    # ★ **本文件默认关闭选择性巩固**（T2.3）。
    #
    # 理由：这个文件测的是**巩固流程本身**（解析/形状/降级/幂等/写库失败/候选落库），
    # 它造的材料是为了"走到写库那一步"，**不保证内容分够高**。
    # 门槛一开，那些材料会被判低价值 → 写库根本不发生 →
    # **13 条原有断言的前提直接崩掉**（实测挂了 4 条）。
    #
    # 选择性巩固的断言在**第 11 节**，那里会显式打开门槛（0.10）并在结束时恢复。
    config.CONSOLIDATE_MIN_CONTENT_SCORE = 0.0

    embedder = MockEmbedder()

    # ------------------------------------------------------------ 1. 解析
    section("1. 解析：坏输出要能部分恢复")

    cards = ce.parse_cards(GOOD_OUTPUT)
    check("标准输出解析出 2 张卡", len(cards) == 2, f"实际 {len(cards)}")
    check("场景/行动/结果/原理四样齐全",
          all(c.scenario and c.action and c.result and c.principle for c in cards),
          f"实际 {[(c.scenario[:8], c.principle) for c in cards]}")
    check("原理被正确读出", cards[0].principle == "扬长避短")

    check("★ 缺标记也能恢复（按字段攒）",
          len(ce.parse_cards(NO_MARKER_OUTPUT)) == 1,
          "模型偶尔会忘写标记，但字段名一般还对 —— 不能因此整批白跑")

    check("★ 完全跑偏的输出解析出 0 张（而不是解析出垃圾）",
          ce.parse_cards(GARBAGE_OUTPUT) == [])

    partial = """<<<卡片开始>>>
场景：只有场景
<<<卡片结束>>>
<<<卡片开始>>>
场景：有场景
行动：也有行动
结果：还有结果
原理：分而治之
<<<卡片结束>>>"""
    check("字段缺一半的卡片也能收（部分可用优于整体失败）",
          len(ce.parse_cards(partial)) == 2)
    check("空输出返回空列表（不抛异常）", ce.parse_cards("") == [])
    check("全角冒号也认", ce.parse_cards("场景：测试\n行动：做了")[0].scenario == "测试")

    # ------------------------------------------------------------ 2. 卡片形状
    section("2. 卡片形状：必须能拼成「场景→行动→结果」")

    text = cards[0].as_summary()
    check("summary 是场景→行动→结果三段式",
          text.startswith("场景：") and "行动：" in text and "结果：" in text,
          f"实际 {text[:40]}")
    check("原理**不进** summary（它是分组键，不是叙述的一部分）",
          "扬长避短" not in text)
    check("原理进 full_text（要参与造向量）", "扬长避短" in cards[0].full_text())
    check("meta 里带 principle（供 by_principle 消费）",
          cards[0].to_meta().get("principle") == "扬长避短")

    # ⚠️ extraction_path 是**提取时**才设的（`parse_cards` 只管解析，不知道材料来自哪一层）。
    #    所以这条要测**走完提取流程**的结果，而不是裸解析的结果 ——
    #    第一版拿裸 parse_cards 的结果断言，失败是测试写错了。
    flowed = ce.extract_cards(
        [{"id": "x", "content": "这道微分方程我直接解解不出来，后来试了换元把它变成标准方程，"
                               "然后就顺利解出来了。这个思路很有用。",
          "type": "user_msg"}],
        StubLLM([GOOD_OUTPUT]),
    )[0][0]
    check("meta 里带 extraction_path（走完提取流程后）",
          flowed.to_meta().get("extraction_path") == "L0→L2",
          f"实际 {flowed.to_meta()}")

    # ------------------------------------------------------------ 3. 触发判据
    section("3. 什么材料值得调 LLM（设计原则 7：省在没价值的地方）")

    check("太短的材料不调 LLM", not ce.should_call_llm("嗯嗯"))
    check("很短的一句话不调 LLM", not ce.should_call_llm("你好"))

    # ⚠️ 这里要**真的跨过字数阈值**。第一版我写的句子只有 37 字，
    #    而阈值是 40 —— 断言"够长"本来就不成立（测试写错，不是实现错）。
    long_text = ("这道微分方程我直接解解不出来，后来试了换元把它变成标准方程，"
                 "然后就顺利解出来了。这个换元的思路我觉得很有用，"
                 "以后遇到解不出来的方程都可以先想办法化成标准形式。")
    check(f"够长的材料才调 LLM（{len(long_text)} 字 ≥ 阈值 {config.EXTRACT_MIN_CHARS}）",
          len(long_text) >= config.EXTRACT_MIN_CHARS and ce.should_call_llm(long_text),
          f"长度 {len(long_text)}，阈值 {config.EXTRACT_MIN_CHARS}")
    check("★ 边界：正好低于字数阈值时不调（判据真的在比字数）",
          not ce.should_call_llm("啊" * (config.EXTRACT_MIN_CHARS - 1)),
          f"长度 {config.EXTRACT_MIN_CHARS - 1}")
    check("★ 边界：达到字数阈值但只有一句 → 仍不调（句数判据独立生效）",
          not ce.should_call_llm("啊" * config.EXTRACT_MIN_CHARS),
          "一个字重复 40 次只有 1 个句子")

    # ------------------------------------------------------------ 4. 降级路径
    section("4. ★ 降级路径：永不静默失败（LLM 出错也不能丢材料）")

    material = [
        {"id": "m1", "content": long_text, "type": "user_msg", "domain": "study"},
        {"id": "m2", "content": "我把这个方法用到别的题上也有效",
         "type": "assistant_msg", "domain": "study"},
    ]

    # 4a. LLM 一直抛异常
    boom = StubLLM([GOOD_OUTPUT], raise_on={1, 2})
    boom_cards, boom_stats = ce.extract_cards(material, boom)
    check("★ LLM 抛异常时有降级卡（不抛出去、不静默）",
          len(boom_cards) == 1 and boom_cards[0].degraded)
    check("降级原因被记下", "模拟 LLM 故障" in boom_cards[0].degrade_reason,
          f"实际 {boom_cards[0].degrade_reason!r}")
    check("降级前重试过一次（共 2 次调用）", boom.calls == 2,
          f"实际调用 {boom.calls} 次")

    # 4b. LLM 输出跑偏
    drift = StubLLM([GARBAGE_OUTPUT, GARBAGE_OUTPUT])
    drift_cards, drift_stats = ce.extract_cards(material, drift)
    check("★ 输出跑偏时也降级（解析不出就当失败）",
          len(drift_cards) == 1 and drift_cards[0].degraded)
    check("重试两次都跑偏才降级", drift.calls == 2, f"实际 {drift.calls}")

    # 4c. 第一次跑偏、第二次正常 → 应该成功（重试的价值）
    retry = StubLLM([GARBAGE_OUTPUT, GOOD_OUTPUT])
    retry_cards, retry_stats = ce.extract_cards(material, retry)
    check("★ 第一次跑偏、第二次正常 → 成功（重试有意义）",
          not retry_cards[0].degraded and retry_cards[0].principle == "扬长避短",
          f"实际 degraded={retry_cards[0].degraded}")

    # 4d. 材料太碎 → 不调 LLM 直接降级
    tiny = [{"id": "t1", "content": "嗯", "type": "user_msg"}]
    tiny_client = StubLLM([GOOD_OUTPUT])
    tiny_cards, tiny_stats = ce.extract_cards(tiny, tiny_client)
    check("★ 材料太碎时不调 LLM（省钱），直接降级",
          tiny_client.calls == 0 and tiny_cards[0].degraded,
          f"实际调了 {tiny_client.calls} 次")
    check("统计里如实记了没调 LLM", tiny_stats["called_llm"] is False)

    # 4e. 降级卡**不编造**
    check("★ 降级卡用的是原话（每个字都真）",
          boom_cards[0].scenario.startswith("这道微分方程"),
          f"实际 {boom_cards[0].scenario[:40]!r}")
    check("降级卡不带 principle（没归纳就不该有原理）",
          boom_cards[0].principle == "")
    check("降级卡带 source_refs（可溯源）",
          set(boom_cards[0].source_refs) == {"m1", "m2"})

    # ------------------------------------------------------------ 5. extraction_path
    section("5. extraction_path 如实标注（规格 C.8）")

    path_l0 = ce.extraction_path_for([{"type": "user_msg"}], from_level="L0")
    check("只有日志层材料 → 标成跳层 L0→L2",
          path_l0 == "L0→L2", f"实际 {path_l0}")
    path_l1 = ce.extraction_path_for([{"type": "user_msg"}, {"type": "phenomenon"}],
                                     from_level="L0")
    check("材料里有 L1 现象 → 标成逐级 L0→L1→L2",
          path_l1 == "L0→L1→L2", f"实际 {path_l1}")
    path_l3 = ce.extraction_path_for([{"type": "user_msg", "principle": "扬长避短"}])
    check("材料里有原理 → 路径里带上 L3",
          "L3" in path_l3, f"实际 {path_l3}")
    check("★ 跳层与逐级**能区分开**（下游据此判置信度）", path_l0 != path_l1)

    norm = ce.extract_cards(material, StubLLM([GOOD_OUTPUT]))[0]
    check("正常提取出的卡也带路径",
          norm[0].extraction_path == "L0→L2", f"实际 {norm[0].extraction_path}")

    # ------------------------------------------------------------ 6. 巩固端到端
    section("6. ★ 巩固端到端：原始记录 → 浓缩层（principle 真的被生产出来了）")

    db = TMP_DIR / "consolidate.db"
    log = LogStore(db)
    condensed = CondensedStore(db)
    stream = MemoryStream(log_store=log, embedder=embedder)

    # 造一个会话：两个话题段（中途换话题）
    turns = [
        "这道微分方程我直接解解不出来，试了换元把它变成标准方程就解出来了。",
        "换元这一步是关键，不然死磕下去也解不出来。",
        "中午吃了红烧肉，食堂做得太甜了，下次还是点清蒸鱼吧。",
        "不过红烧肉便宜，清蒸鱼贵不少，得看当天预算。",
    ]
    for turn in turns:
        stream.write(turn, "user_msg", session_id="win1", domain="study",
                     importance=0.6)

    fake = StubLLM([GOOD_OUTPUT])
    consolidator = Consolidator(
        log_store=log, condensed_store=condensed, embedder=embedder, llm_client=fake,
    )
    report = consolidator.consolidate_window("win1")

    check("巩固跑起来了", report.ok, f"错误 {report.errors}")
    check("处理了至少 1 个段", report.segments >= 1, f"实际 {report.segments}")
    check("产出了卡片", report.cards >= 1, f"实际 {report.cards}")
    check("浓缩层里有了记录", condensed.count() >= 1, f"实际 {condensed.count()}")
    check("报告能打印成人话", "巩固（" in report.summary())

    stored = condensed.list_all()
    check("★ 浓缩记录带了 principle（生产端真的在工作）",
          any(r.get("principle") for r in stored),
          f"实际 {[(r.get('summary') or '')[:16] for r in stored]} / "
          f"原理 {[r.get('principle') for r in stored]}")
    check("★ 浓缩记录带 source_refs（向下链）",
          any(r.get("source_refs") for r in stored))
    check("★ 浓缩记录带 extraction_path（规格 C.8）",
          all(r.get("extraction_path") for r in stored),
          f"实际 {[r.get('extraction_path') for r in stored]}")
    check("浓缩记录是**暂定**状态（一次观察 = 假设）",
          all(r.get("status") == "provisional" for r in stored),
          "用户要求：一次观察就提取，但标出它是假设")
    check("evidence_level 标为 hypothesis",
          all(r.get("evidence_level") == "hypothesis" for r in stored))
    check("observations 从 1 开始（不设样本量门槛）",
          all(int(r.get("observations") or 0) >= 1 for r in stored))
    check("原始记录被标记为已巩固", report.marked == len(turns),
          f"实际标记 {report.marked} 条，材料 {len(turns)} 条")

    # ------------------------------------------------------------ 7. 幂等
    section("7. ★ 幂等：同一批材料跑第二遍不产生重复记忆")

    count_after_first = condensed.count()
    second = consolidator.consolidate_window("win1")
    check("★ 第二遍没有可处理的材料（已巩固的会被过滤）",
          second.segments == 0 and second.cards == 0,
          f"实际 段 {second.segments} 卡 {second.cards}")
    check("★ 浓缩层条数没有增加（没有重复记忆）",
          condensed.count() == count_after_first,
          f"跑前 {count_after_first}，跑后 {condensed.count()}")

    # 强行让同一批材料再走一遍（绕过 consolidated 过滤），验证查重
    forced = Consolidator(
        log_store=log, condensed_store=condensed, embedder=embedder,
        llm_client=StubLLM([GOOD_OUTPUT]),
    )
    before = condensed.count()
    pending_again = [r for r in log.query_recent(50) if r["type"] != "seed"]
    # ⚠️ `mark=True`（**不是 False**）。
    #
    # 这两条断言测的是**写入侧查重**（`add_or_merge` 命中已有记录就合并、不新建）。
    # 而我修 P0-4 时把 `mark=False` 改成了真 dry-run —— dry-run 分支走的是
    # `dedup_check`（只读判断），**根本不经过 `add_or_merge`**。
    # 于是这两条断言换成了在测"dry-run 能不能发现已有记录"，
    # 而 `no_dedup_on_write` 这个故障注入（patch `add_or_merge`）**再也抓不住它们**
    # —— 它们变成了**假绿**：我刚把断言从 2 条红变成 0 条红，就是这么来的。
    #
    # 所以这里必须用 `mark=True` 真跑一遍，才真的在测写入查重。
    # （`_run` 直接给 pending，不经过 `_pending` 的 consolidated 过滤，所以能重跑同一批材料。）
    forced_report = forced._run(pending_again, type(second)(mode="强制重跑"), mark=True)
    check("★ 强制重跑同一批材料：走的是**合并**而不是新建",
          forced_report.merged > 0 and forced_report.created == 0,
          f"实际 created={forced_report.created} merged={forced_report.merged}")
    check("★ 强制重跑后浓缩层条数仍然没变（查重生效）",
          condensed.count() == before,
          f"跑前 {before}，跑后 {condensed.count()} —— "
          f"不查重的话任务重跑就会堆重复记忆")

    # ------------------------------------------------------------ 8. 空输入与边界
    section("8. 空输入与边界")

    empty_db = TMP_DIR / "empty.db"
    empty_consolidator = Consolidator(
        log_store=LogStore(empty_db), condensed_store=CondensedStore(empty_db),
        embedder=embedder, llm_client=StubLLM([GOOD_OUTPUT]),
    )
    empty_report = empty_consolidator.consolidate_window("不存在")
    check("空会话不崩、报告全零",
          empty_report.segments == 0 and empty_report.cards == 0)

    try:
        ce.extract_cards(material, None)
        check("不给 LLM 客户端要报错（而不是静默降级）", False)
    except ValueError:
        check("不给 LLM 客户端要报错（而不是静默降级）", True)

    # ------------------------------------------------------------ 9. P0-2
    section("9. ★ P0-2：提取失败/被跳过的材料**不许**被标成已巩固")

    # 这一节是**反例测试**，验的是外部审查抓出的 P0-2（我复核成立）：
    #
    #     `_run()` 的循环里遇到失败只 `continue`，
    #     但循环**结束后**无条件把 `pending` 里**全部**记录标成已巩固。
    #     而 `_pending()` 会过滤掉 `consolidated` 的记录
    #     → **这些材料以后永远不会再被巩固 = 永久丢失**。
    #
    # 四种失败路径都要覆盖（少一种就漏一种丢法）：
    #     ① 太短被跳过（EXTRACT_MIN_CHARS）
    #     ② 超上限被截断（CONSOLIDATE_MAX_SEGMENTS）
    #     ③ 提取抛异常
    #     ④ 写浓缩层失败
    #
    # 做法：用一个**假 segmenter** 把 N 条记录一一对应切成 N 段，
    # 于是每段走哪条分支完全可控（真 segmenter 的切法不受控，测不了这个）。
    from memory.segmenter import Segment

    class OneSegmentPerRecord:
        """一条记录一段 —— 让"哪段走哪条分支"完全可控。

        ⚠️ 这里**不自己 `Segment(...)`**：`Segment` 的字段（比如首末时间戳）
        不该由测试猜。直接用真 `segment_records([一条记录])` 把它构造出来，
        然后再把 `index` 改成我们想要的值。字段名变了也不影响这里。
        """

        def segment_records(self, records, embedder):
            from memory.segmenter import segment_records as real_segment

            out = []
            for i, r in enumerate(records):
                seg = real_segment([r], embedder)[0]
                seg.index = i
                out.append(seg)
            return out

    # ⚠️ 标记词必须与材料正文**逐字连续**才能 `in` 匹配上。
    #    我第一版用 "写入失败" 当判据，而材料写的是"写入**浓缩层的那一步**失败" ——
    #    四个字不连续 → 匹配不上 → 注入静默失效 → 测试红了但**红的是测试数据**。
    #    所以改用不会和正文撞车的标记词。
    EXTRACT_BOOM = "提取故障标记"
    WRITE_BOOM = "写库故障标记"

    def _fake_extract(material, llm_client, **kwargs):
        """按材料内容决定这条材料"成功"还是"失败"。"""
        text = " ".join(str(r.get("content") or "") for r in material)
        # 记录 `_run` 实际把哪条材料送进了提取（诊断"标记了谁"用）
        handled.append([str(r.get("id"))[:8] for r in material])
        if EXTRACT_BOOM in text:
            raise RuntimeError("模拟提取故障")
        cards = [_FakeCard(text), _FakeCard(text + "（第二张）")]
        return cards, {"called_llm": True, "cache_hit": False, "new_principles": []}

    handled: list[list[str]] = []

    class _FlakyStore:
        """包一层真 CondensedStore：对指定内容抛异常，模拟"写库失败"。"""

        def __init__(self, inner):
            self.inner = inner
            self.calls = []          # 记录每次 add_or_merge 收到的摘要，排查用

        def __getattr__(self, name):
            return getattr(self.inner, name)

        def add_or_merge(self, summary, *a, **k):
            self.calls.append(str(summary))
            if WRITE_BOOM in str(summary):
                raise RuntimeError("模拟写库故障")
            return self.inner.add_or_merge(summary, *a, **k)

    class _FakeCard:
        degraded = False

        def __init__(self, text):
            self._text = text
            self.source_refs = []
            self.principle = None
            self.extraction_path = "L0→L2"

        @property
        def is_empty(self):
            return False

        def as_summary(self):
            return self._text

        def full_text(self):
            return self._text

        def to_meta(self):
            return {}

    p02_db = TMP_DIR / "p02.db"
    p02_log = LogStore(p02_db)
    p02_cond = CondensedStore(p02_db)
    p02_embedder = MockEmbedder()

    # ⚠️ 这里要让**四种失败路径同时被覆盖**，而"过滤"与"截断"会互相影响，
    #    很容易算错（我连错两次）：
    #
    #      · `_pending()` 按时间升序 → 段的序号就是插入顺序 0,1,2,3,4
    #      · 先按"太短"过滤掉 ①（short），再截断到上限
    #
    #    所以设 max=3 时，`workable` = [②ok1, ③boom, ④over]（①被过滤、⑤被截断）：
    #
    #         ① short    → 被**过滤**（太短）
    #         ② ok1      → 成功（唯一该被标记的）
    #         ③ boom     → 提取抛异常
    #         ④ over     → 被**截断**（第 3 条之后）
    #         （⑤ writefail 在更后面，同样被截断）
    #
    #    于是提取失败 + 截断两种路径都测得到；写库失败那条改用**同一段内**
    #    由 `_FlakyStore` 抛异常来覆盖 —— 见下面 ⑤ 的说明。
    #
    #      · `_pending()` 按时间升序 → 段的序号就是插入顺序 0,1,2,3
    #      · 先按"太短"过滤掉 ③（1 个字符），再截断到上限 2
    #      → `workable` = [①oc1(成功), ②boom(提取抛异常)]，④over 被截断
    #
    #    设 max=3 会变成 workable=[oc1, boom, over]（over 被真处理），
    #    于是"截断"那条断言实际测的是别的 —— 我就是在这一步连错两次。
    old_max = config.CONSOLIDATE_MAX_SEGMENTS
    config.CONSOLIDATE_MAX_SEGMENTS = 2
    try:
        # ⚠️ **顺序决定谁被过滤、谁被截断** —— 这两件事会互相影响，很容易算错
        #    （我在这里连错三次，每次都是测试设计的错，不是实现的错）。
        #
        #    现在这样排，`workable` 的结果是**唯一确定**的：
        #      ① oc1     够长 → 进 workable（成功，唯一该被标记的）
        #      ② boom    够长 → 进 workable（提取抛异常）
        #      ③ short_g **只有 1 个字符** → 被"太短"**过滤**掉
        #      ④ over    → 前面已有 2 条，被 `CONSOLIDATE_MAX_SEGMENTS=2` **截断**
        #
        #    所以两种"跳过"路径（过滤 / 截断）各有一条专线，不会互相遮住。
        #
        #    另外：**写库失败**不在这里测 —— 它需要落进 workable 才有意义，
        #    否则断言测的是"被截断"而不是 `write_failed`（假绿）。见 9b 小节。
        ok1_id = p02_log.add({
            "content": ("面对难解的微分方程时，我改用换元把它化成标准形式再往下解，"
                        "这样就能直接套公式了，比正面死磕有效得多。"),
            "type": "user_msg", "session_id": "p02", "importance": 0.6,
            "embedding": p02_embedder.embed("换元把方程化成标准形式"),
        })
        boom_id = p02_log.add({
            "content": ("这一段带提取故障标记，会让提取环节抛出异常，用来验证提取失败段的"
                        "原始材料会不会被误标成已经巩固，从而以后再也取不出来。"),
            "type": "user_msg", "session_id": "p02", "importance": 0.6,
            "embedding": p02_embedder.embed("提取失败的段"),
        })
        # 太短（1 个字符）→ 被"太短"过滤掉
        short_g_id = p02_log.add({
            "content": "嗯", "type": "user_msg", "session_id": "p02",
            "importance": 0.5, "embedding": p02_embedder.embed("嗯"),
        })
        # 够长，但排在段数上限之后 → 被截断
        over_id = p02_log.add({
            "content": ("这一段排在段数上限之后，会被这一轮的截断逻辑跳过去，"
                        "它的原始材料不应该被标成已经巩固，因为它压根没被处理过。"),
            "type": "user_msg", "session_id": "p02", "importance": 0.6,
            "embedding": p02_embedder.embed("超上限被截断的段"),
        })

        flaky = _FlakyStore(p02_cond)

        p02 = Consolidator(
            log_store=p02_log,
            condensed_store=flaky,
            embedder=p02_embedder,
            llm_client=StubLLM([GOOD_OUTPUT]),
            segmenter=OneSegmentPerRecord(),
            extractor=type("X", (), {"extract_cards": staticmethod(_fake_extract)}),
        )

        pending = p02._pending("p02")
        check("探针：待巩固材料是 4 条", len(pending) == 4, f"实际 {len(pending)}")
        # 排查用：把 pending 的**真实顺序**打出来（顺序决定谁被 CONSOLIDATE_MAX_SEGMENTS 截断）
        order = [(i, str(r.get("id")), str(r.get("content") or "")[:12])
                 for i, r in enumerate(pending)]

        # ⚠️ 必须调 `_run` 而不是 `consolidate_window`：上限要在 `_run` 内部生效。
        #    上面设 max=3 + ①被过滤 → `workable` = [②ok1, ③boom, ④over]，
        #    于是这一轮覆盖三种路径：成功 / 提取抛异常 / 被截断。
        #    （写库失败**不在这一轮**，见 9b。）
        from memory.consolidator import ConsolidationReport

        # 捕获 `mark_consolidated` 真正收到的 id（排查 + 也是"标记了谁"的直接证据）
        captured: list[list[str]] = []
        _real_mark = p02_log.mark_consolidated

        def _spy_mark(ids, *a, **k):
            captured.append([str(i) for i in ids])
            return _real_mark(ids, *a, **k)

        p02_log.mark_consolidated = _spy_mark
        try:
            report = p02._run(pending, ConsolidationReport(mode="P0-2 反例"), mark=True)
        finally:
            p02_log.mark_consolidated = _real_mark

        def _consolidated(ids):
            """从库里重新读这些记录的 consolidated 标记（不靠内存里的 pending）。"""
            return {i: int(p02_log.get(i).get("consolidated") or 0) for i in ids}

        flags = _consolidated([ok1_id, boom_id, short_g_id, over_id])
        names = {"ok1": ok1_id, "boom": boom_id,
                 "short": short_g_id, "over": over_id}
        snapshot = ("标记快照 " + str({k: flags[v] for k, v in names.items()})
                    + f"｜marked={report.marked}"
                    + f"｜待巩固顺序 {order}"
                    + f"｜report.segments={report.segments}"
                    + f"｜mark_consolidated 实际收到 {captured}"
                    + f"｜_run 实际处理了 {handled}" + "｜")

        check("★ 太短被过滤的段**没有**被标已巩固（否则永久丢失）",
              flags[short_g_id] == 0,
              snapshot + " 它以后还会被重新取出来（信息够了再处理）")
        check("★★ 提取抛异常的段**没有**被标已巩固（P0-2 的正脸）",
              flags[boom_id] == 0,
              snapshot + " 标了就永远不再巩固 → 这段材料永久丢失")
        check("★★ 被段数上限截断的段**没有**被标已巩固",
              flags[over_id] == 0,
              snapshot + " 它这轮根本没被处理，标掉就是静默失败")

        check("★ 成功处理的段**要**被标已巩固（别修过头）",
              flags[ok1_id] == 1,
              snapshot + " 修 P0-2 不能变成'什么都不标'，那就永远重复巩固")
        check("被标记的条数 == 真正成功的段数（不是全部 pending）",
              report.marked == 1,
              snapshot + " 成功的段只有 1 个")
        check("错误被如实记进 report（不许静默失败）",
              len(report.errors) >= 1,
              f"实际 errors={report.errors}")

        # 再跑一次：没被标记的材料必须能被**重新取出来**
        again = p02._pending("p02")
        again_ids = {str(r.get("id")) for r in again}
        again_detail = [
            (str(r.get("id"))[:8], int(r.get("consolidated") or 0))
            for r in p02_log.query_recent(20)
        ]
        check("★ 失败段的材料下一轮**还能被取到**（这才是'没丢'的判据）",
              str(boom_id) in again_ids and str(over_id) in again_ids,
              f"下一轮取到 {len(again_ids)} 条：{sorted(i[:8] for i in again_ids)}"
              f"｜库里 (id前8, consolidated) = {again_detail}"
              f"｜名字对照 {{'ok1': '{str(ok1_id)[:8]}', 'boom': '{str(boom_id)[:8]}', "
              f"'short': '{str(short_g_id)[:8]}', 'over': '{str(over_id)[:8]}'}}")
        check("已成功的那条不会再被取出来（幂等仍然成立）",
              str(ok1_id) not in again_ids)
    finally:
        config.CONSOLIDATE_MAX_SEGMENTS = old_max

    # ------------------------------------------------------------ 9b
    section("9b. ★ P0-2（续）：**写库失败**的段也不许被标记")

    # ⚠️ 这一条**必须单独一轮**验证。
    #
    # 我本来把它塞在上面那一轮里，但它排在 `CONSOLIDATE_MAX_SEGMENTS` 之外，
    # 于是那条断言实际测的是"**被截断**所以没标记"，而不是 `write_failed` 这个判据
    # —— **假绿**：把 `write_failed` 那行删掉，断言照样是绿的。
    # （这正是"断言看起来在测 A，实际测的是 B"。）
    #
    # 所以这里用一个**只含一条材料**的小库，让 max=1 保证它一定落进 workable。
    p02b_db = TMP_DIR / "p02b.db"
    p02b_log = LogStore(p02b_db)
    p02b_cond = CondensedStore(p02b_db)
    p02b_embedder = MockEmbedder()
    flaky_b = _FlakyStore(p02b_cond)

    only_id = p02b_log.add({
        "content": ("这一段带写库故障标记，会被送进提取并成功产出卡片，"
                    "但写入浓缩层那一步必定失败，用来精确验证 write_failed 判据。"),
        "type": "user_msg", "session_id": "p02b", "importance": 0.6,
        "embedding": p02b_embedder.embed("写库故障标记"),
    })

    old_max2 = config.CONSOLIDATE_MAX_SEGMENTS
    config.CONSOLIDATE_MAX_SEGMENTS = 1
    try:
        p02b = Consolidator(
            log_store=p02b_log,
            condensed_store=flaky_b,
            embedder=p02b_embedder,
            llm_client=StubLLM([GOOD_OUTPUT]),
            segmenter=OneSegmentPerRecord(),
            extractor=type("X", (), {"extract_cards": staticmethod(_fake_extract)}),
        )
        from memory.consolidator import ConsolidationReport as _CR

        pending_b = p02b._pending("p02b")
        report_b = p02b._run(pending_b, _CR(mode="P0-2b 写库失败"), mark=True)
        flag_b = int(p02b_log.get(only_id).get("consolidated") or 0)

        b_detail = (f"｜写库真的被调到了 {len(flaky_b.calls)} 次"
                    f"｜report.marked={report_b.marked}"
                    f"｜report.cards={report_b.cards}"
                    f"｜report.created={report_b.created}"
                    f"｜errors={report_b.errors}｜")

        check("前置条件：写库那一步**真的被调到了**（否则这条断言是空转）",
              len(flaky_b.calls) >= 1, b_detail)
        check("前置条件：写库**真的失败了**（浓缩层里没有它的产物）",
              report_b.cards == 0 and report_b.created == 0, b_detail)
        check("★★ 写库失败的段**没有**被标已巩固（两头空的正脸）",
              flag_b == 0, b_detail)
        check("写库失败被如实记进 report.errors（不许静默失败）",
              any("写入失败" in e for e in report_b.errors), b_detail)
        check("★ 它的材料下一轮还能被取到（下一轮才有机会重试）",
              str(only_id) in {str(r.get("id")) for r in p02b._pending("p02b")},
              b_detail)
    finally:
        config.CONSOLIDATE_MAX_SEGMENTS = old_max2

    # ------------------------------------------------------------ 9c
    section("9c. ★ P0-4：mark=False 是**真 dry-run**（只看不落库）")

    # 外部审查抓出（我复核成立）：docstring 写着"只看不落库（调试用）"，
    # 但实测**仍然写了浓缩层** —— 只有原始记录的标记被跳过了。
    #
    # 这是"文档说的和代码做的不一样"，而且更糟的是：
    # **调试用的 dry-run 留下了真实副作用**，等于调试动作污染了生产数据。
    p02c_db = TMP_DIR / "p02c.db"
    p02c_log = LogStore(p02c_db)
    p02c_cond = CondensedStore(p02c_db)
    p02c_embedder = MockEmbedder()

    p02c_log.add({
        "content": ("这一段材料足够长，用来验证 mark=False 的 dry-run 语义："
                    "它应该报告会写出什么，但一条都不许真的落进浓缩层。"),
        "type": "user_msg", "session_id": "p02c", "importance": 0.6,
        "embedding": p02c_embedder.embed("dry-run 验证材料"),
    })
    p02c_only_id = str(p02c_log.query_recent(5)[0]["id"])

    old_max3 = config.CONSOLIDATE_MAX_SEGMENTS
    config.CONSOLIDATE_MAX_SEGMENTS = 1
    try:
        p02c = Consolidator(
            log_store=p02c_log,
            condensed_store=p02c_cond,
            embedder=p02c_embedder,
            llm_client=StubLLM([GOOD_OUTPUT]),
            segmenter=OneSegmentPerRecord(),
            extractor=type("X", (), {"extract_cards": staticmethod(_fake_extract)}),
        )
        before_count = p02c_cond.count()
        dry = p02c.consolidate_window("p02c", mark=False)

        check("★★ dry-run **不写浓缩层**（这是 P0-4 的正脸）",
              p02c_cond.count() == before_count,
              f"跑前 {before_count} 条，跑后 {p02c_cond.count()} 条 —— "
              "调试动作不该留下真实副作用")
        check("★★ dry-run **不标记**原始记录（否则材料被'消费'掉了）",
              int(p02c_log.get(p02c_only_id).get("consolidated") or 0) == 0,
              "dry-run 把材料标掉 = 下次真跑时它已被跳过，等于丢了")
        check("★ 但 dry-run 要报告「会写出什么」（否则只是空跑，调试没用）",
              dry.cards >= 1 and (dry.created + dry.merged) >= 1,
              f"cards={dry.cards} created={dry.created} merged={dry.merged}")
        check("dry-run 的 marked 恒为 0",
              dry.marked == 0, f"实际 {dry.marked}")

        # 真跑一次对照：这次必须落库
        real = p02c.consolidate_window("p02c", mark=True)
        check("（对照）mark=True 时真的落库了",
              p02c_cond.count() > before_count,
              f"跑前 {before_count}，跑后 {p02c_cond.count()}")
        check("（对照）mark=True 时真的标记了",
              real.marked >= 1, f"实际 marked={real.marked}")
    finally:
        config.CONSOLIDATE_MAX_SEGMENTS = old_max3

    # ------------------------------------------------------------ 10. P1-11
    section("10. ★ P1-11：原理候选要**落库**（不能只在内存里渲染完就丢）")

    # 外部审查 P1-11（我复核成立）：
    #   > 原理候选**只在内存里渲染**，没有持久化、审核状态、版本 ——
    #   > **我文档里说"待人工确认"，但那套治理闭环并不存在**
    #
    # 修之前：`report.new_principles` 收集名字 → `report.lines()` 打印 → **随报告丢掉**。
    # 下次再遇到同一个名字，又是"第一次见到" —— 于是**没人能看见它反复出现**，
    # 而那正是"该不该收进主清单"的唯一依据。
    from store.principle_store import PrincipleCandidateStore

    p11_db = TMP_DIR / "p11.db"
    p11_log = LogStore(p11_db)
    p11_cond = CondensedStore(p11_db)
    p11_cand = PrincipleCandidateStore(p11_db)
    p11_embedder = MockEmbedder()

    class _PrincipleCard:
        """固定原理名的假卡。空字符串 = 用户说的「没有哲学上层的经验」。"""

        degraded = False
        extraction_path = "L0→L2"
        source_refs: list = []

        def __init__(self, principle: str) -> None:
            self.principle = principle

        @property
        def is_empty(self) -> bool:
            return False

        def as_summary(self) -> str:
            return f"关于 {self.principle or '(无原理)'} 的一条经验"

        def full_text(self) -> str:
            return self.as_summary()

        def to_meta(self) -> dict:
            return {}

    def _run_once(text: str, principle: str, tag: str, prior_ids: list[str]):
        """跑一轮单段巩固，让提取器吐出指定的原理名。

        ⚠️ **材料必须超过 `EXTRACT_MIN_CHARS`（40 字符）**，否则会被"太短"过滤掉，
        `workable` 变空、`extract_cards` **压根不会被调用** ——
        然后你会以为是"候选落库坏了"，其实是测试数据太短。
        （我这一节第一版就是这么红的：材料 32 字符。查出来的办法是
          在假提取器里打印"被调用了"。）

        ⚠️ **显式传 `prior_ids`**（上一轮已处理的记录 id），而不是依赖
        `_pending` 的过滤 —— 那会隐式依赖 `mark_consolidated` 是否正确，
        测试就变成在测别的东西了（本项目栽过好几次）。
        """
        if len(text) < config.EXTRACT_MIN_CHARS:
            raise ValueError(
                f"测试材料太短（{len(text)} < {config.EXTRACT_MIN_CHARS}），"
                "会被 workable 过滤掉，测不到候选登记"
            )
        rec_id = p11_log.add({
            "content": text, "type": "user_msg", "session_id": "p11",
            "importance": 0.6, "embedding": p11_embedder.embed(tag),
        })

        def _fake(material, llm_client, **kwargs):
            return [_PrincipleCard(principle)], {
                "called_llm": True, "cache_hit": False,
                "new_principles": [principle] if principle else [],
            }

        consolidator = Consolidator(
            log_store=p11_log, condensed_store=p11_cond,
            embedder=p11_embedder, llm_client=StubLLM([GOOD_OUTPUT]),
            segmenter=OneSegmentPerRecord(),
            extractor=type("X", (), {"extract_cards": staticmethod(_fake)}),
            candidate_store=p11_cand,
        )
        # ⚠️ 材料只传**当前这一条**。
        #    我第一版传的是 `prior_ids + [rec_id]`（累积所有记录），
        #    于是第 2 轮有 2 条 → 切 2 段 → `extract_cards` 被调 2 次
        #    → `propose` 也被调 2 次 → `occurrences` 变成 3 而不是 2。
        #    测的是"同一轮里提了两次"，而不是"两轮各提一次"（我要的是后者）。
        #    `prior_ids` 仍然收着（用于防串味的自查），但**不进材料**。
        report = consolidator._run(
            [p11_log.get(rec_id)],
            ConsolidationReport(mode=f"P1-11 {tag}"), mark=True)
        return report, prior_ids + [rec_id]

    prior: list[str] = []

    # 第 1 次：提出"欲擒故纵"
    rep1, prior = _run_once(
        "第一个段：先放对手一步，等他松懈下来之后再收网，这个套路在很多地方都能用得上，不只是打仗。",
        "欲擒故纵", "第1次", prior)
    check("★ 候选**真的落库了**（不是只在 report 里）",
          p11_cand.count() == 1 and rep1.candidates_created == 1,
          f"库中 {p11_cand.count()} 条，report.created={rep1.candidates_created}")

    first = p11_cand.pending()[0]
    check("★ occurrences 从 1 开始", int(first["occurrences"]) == 1,
          f"实际 {first['occurrences']}")
    check("★ 落库的候选带状态（可审核）", first["status"] == "pending",
          f"实际 {first['status']}")
    check("★ 带了触发它的上下文（人工审核要看这个）",
          bool(first.get("example_summary")),
          "没有上下文的话，审核的人不知道该不该收编")

    # 第 2 次：再提"欲擒故纵" → 累加，**不新建**
    rep2, prior = _run_once(
        "第二个段：欲擒故纵这一招在谈判桌上同样好用，先主动让出一步再争取更多，效果往往很明显。",
        "欲擒故纵", "第2次", prior)
    check("★★ 第二次遇到同一个名字：**累加次数**而不是新建行",
          p11_cand.count() == 1 and rep2.candidates_updated == 1
          and rep2.candidates_created == 0,
          f"库中 {p11_cand.count()} 条，created={rep2.candidates_created} "
          f"updated={rep2.candidates_updated}")
    check("★★ occurrences 变成 2（这就是「该不该收编」的依据）",
          int(p11_cand.pending()[0]["occurrences"]) == 2,
          f"实际 {p11_cand.pending()[0]['occurrences']} —— "
          "不累加的话每行都是 1 次，谁都不像反复出现")

    # 第 3 次：一个名字只出现 1 次 → 单独成候选（不该被硬塞进已有候选）
    rep3, prior = _run_once(
        "第三个段：正面打不过就避开对方的锋芒，等他疲了再集中力量打，这个做法在竞争里是通用的。",
        "避实击虚", "第3次", prior)
    check("★ 只出现一次的原理名单独成候选（不硬塞）",
          p11_cand.count() == 2 and rep3.candidates_created == 1,
          f"库中 {p11_cand.count()} 条")
    names = {r["name"] for r in p11_cand.list_all()}
    check("候选里两个名字都在", names == {"欲擒故纵", "避实击虚"}, f"实际 {names}")
    check("按 occurrences 降序：出现多的排前面（最该先看）",
          p11_cand.list_all()[0]["name"] == "欲擒故纵",
          f"实际第一条 {p11_cand.list_all()[0]['name']}")

    # 第 4 次：**没有原理**的经验 → 不该产生候选
    before_count = p11_cand.count()
    rep4, prior = _run_once(
        "第四个段：这一条经验只是某个单域场景下的临时办法，抽象不出什么通用原理来，就留在这里。",
        "", "第4次", prior)
    check("★ 没有原理的经验**不产生候选**（空名字不是候选）",
          p11_cand.count() == before_count and rep4.candidates_created == 0,
          f"库中 {p11_cand.count()} 条（跑前 {before_count}）")

    # 审核闭环
    cid = first["id"]
    check("approve 能收编", p11_cand.approve(cid, reviewed_by="用户")
          and p11_cand.get(cid)["status"] == "approved")
    check("收编后 reviewed_by / reviewed_at 有记录",
          p11_cand.get(cid)["reviewed_by"] == "用户"
          and bool(p11_cand.get(cid)["reviewed_at"]))
    check("approve 之后它不在 pending 里（审核队列会变短）",
          cid not in {r["id"] for r in p11_cand.pending()})
    check("非法状态被拒",
          _raises(lambda: p11_cand._set_status(cid, "乱写", "x")))
    stats11 = p11_cand.stats()
    check("stats 按状态统计（第一眼要看积压多少待审）",
          stats11.get("approved") == 1 and stats11.get("pending") == 1,
          f"实际 {stats11}")

    # reject 仍**保留理由**（防"同一个人被反复提出来"）
    other = p11_cand.pending()[0]
    check("reject 能拒绝并留理由",
          p11_cand.reject(other["id"], "这个说法太具体，不算通用原理")
          and "太具体" in (p11_cand.get(other["id"])["reject_reason"] or ""),
          f"实际 {p11_cand.get(other['id'])}")
    check("被拒绝的候选**留在库里**（不删行，免得又被提一遍）",
          p11_cand.get(other["id"]) is not None)

    # 空名字要报错（不静默）
    check("空名字报错（不静默吞掉）",
          _raises(lambda: p11_cand.propose("   ")))

    # ============================================================ T2.3 选择性巩固
    section("11. ★★ T2.3 选择性巩固：低价值簇被丢弃（M2 验收第 4 条）")

    # ★ 本节**打开**门槛（文件开头默认关着，见那里的说明）
    config.CONSOLIDATE_MIN_CONTENT_SCORE = 0.10

    # 说明为什么要用"内容分"而不是"总分"：
    #   `RuleImportanceScorer` 的长度项权重 0.30，40 字就白拿 0.20 ——
    #   "长但空"的寒暄总分能到 0.195~0.30，**用总分判断会被长度骗过去**。
    from memory.consolidator import _segment_content_score
    from memory.memory_stream import RuleImportanceScorer, SIGNAL_WEIGHTS

    _scorer = RuleImportanceScorer()

    def _content(text: str) -> float:
        total, hits = _scorer.score_with_hits(text)
        return total - SIGNAL_WEIGHTS["length"] * hits["length"]

    check("★★ 纯寒暄的长段（40+ 字）内容分是 0（长度不加分）",
          _content("嗯。对。是的。好的。行。可以。没问题。就这样吧。" * 2) == 0.0,
          f"实际 {_content('嗯。对。是的。好的。行。可以。没问题。就这样吧。' * 2):.3f}")
    check("★★ 但它**总分**能到 0.2+（这就是为什么不能用总分）",
          _scorer.score("嗯。对。是的。好的。行。可以。没问题。就这样吧。" * 2) >= 0.2,
          f"实际 {_scorer.score('嗯。对。是的。好的。行。可以。没问题。就这样吧。' * 2):.3f}")
    check("★ 中价值（准备考试）内容分 > 门槛",
          _content("我在准备考试。弱项是某门课。这两门都要多练。")
          >= config.CONSOLIDATE_MIN_CONTENT_SCORE,
          f"实际 {_content('我在准备考试。弱项是某门课。这两门都要多练。'):.3f}")
    check("★ 高价值决策内容分明显更高",
          _content("我决定以后每天先做三道难题再刷基础题。这样效率会高很多。")
          > _content("我在准备考试。弱项是某门课。这两门都要多练。"))

    # ---- 端到端：低价值段被归档、高价值段正常巩固
    t23_db = TMP_DIR / "t23.db"
    t23_log = LogStore(t23_db)
    t23_cond = CondensedStore(t23_db)
    t23_stream = MemoryStream(
        log_store=t23_log, embedder=MockEmbedder()
    )
    base23 = datetime(2026, 10, 18, 9, 0, tzinfo=timezone.utc)
    NOISE = ("嗯。对。是的。好的。行。可以。没问题。就这样吧。"
             "嗯嗯。对对对。好好好。行行行。知道了。了解了。明白。")
    for i in range(3):
        t23_stream.write(NOISE, "user_msg", session_id="s", importance=0.03,
                         timestamp=(base23 + timedelta(seconds=i)).isoformat(
                             timespec="milliseconds"))
    for i, text in enumerate([
        "我决定以后每天先做三道难题再刷基础题。",
        "这样效率会比现在高很多，不至于一直卡着。",
    ]):
        t23_stream.write(text, "user_msg", session_id="s", importance=0.65,
                         timestamp=(base23 + timedelta(hours=2, seconds=i)).isoformat(
                             timespec="milliseconds"))

    t23_consolidator = Consolidator(
        log_store=t23_log, condensed_store=t23_cond,
        embedder=MockEmbedder(), llm_client=StubLLM([GOOD_OUTPUT]),
    )
    t23_report = t23_consolidator.consolidate_recent(mark=True)

    check("★★ 低价值段被跳过（`low_value_segments >= 1`）",
          t23_report.low_value_segments >= 1,
          f"实际 {t23_report.low_value_segments}")
    check("★★ 低价值的原始记录被**归档**（不再参与检索）",
          t23_report.archived == 3, f"实际 {t23_report.archived} 条")
    t23_rows = t23_log.query_recent(limit=50)
    archived = [r for r in t23_rows if r.get("archived")]
    active = [r for r in t23_rows if not r.get("archived")]
    check("★★ 归档的正是那 3 条寒暄",
          len(archived) == 3 and all("嗯" in r["content"] for r in archived),
          f"实际 {[r['content'][:6] for r in archived]}")
    check("★★ 高价值的 2 条**没被归档**", len(active) == 2,
          f"实际 {len(active)} 条")
    check("★ 低价值段**没调 LLM**（省钱）", t23_report.llm_calls <= 1,
          f"实际 {t23_report.llm_calls} 次")

    # 2026-10-20 审计：只标 archived 不标"已处置"，定时巩固会永久重扫。
    second23 = t23_consolidator.consolidate_recent(mark=True)
    check("★★ 低价值段不会被下一次巩固重复扫描",
          second23.low_value_segments == 0 and second23.segments == 0,
          f"实际 low_value={second23.low_value_segments} "
          f"segments={second23.segments}")

    # ---- 保护条款：没打过分的记录**不许**被归档
    #
    # ⚠️ 这是最危险的一条：如果一段记录的 importance 全是 0（**没打分**），
    #    `_segment_content_score` 只看 content 字段，判定是 0 →
    #    不加保护就会把"没打分的数据"静默归档，**比不筛更糟**。
    unscored_db = TMP_DIR / "t23_unscored.db"
    unscored_log = LogStore(unscored_db)
    unscored_cond = CondensedStore(unscored_db)
    unscored_stream = MemoryStream(log_store=unscored_log, embedder=MockEmbedder())
    for i in range(3):
        # ⚠️ 必须**显式传 0**。不传会走 RuleImportanceScorer（有分），
        #    那就不是没打分了 —— 第一版就是这么写错的。
        unscored_stream.write("嗯。对。是的。好的。行。可以。没问题。就这样吧。",
                              "user_msg", session_id="s", importance=0.0,
                              timestamp=(base23 + timedelta(seconds=i)).isoformat(
                                  timespec="milliseconds"))
    unscored_report = Consolidator(
        log_store=unscored_log, condensed_store=unscored_cond,
        embedder=MockEmbedder(), llm_client=StubLLM([GOOD_OUTPUT]),
    ).consolidate_recent(mark=True)
    check("★★★ **没打过分**的记录**不许**被归档（保护条款）",
          unscored_report.archived == 0, f"实际归档 {unscored_report.archived} 条")

    # ---- 误判要能救回来（unarchive）
    restored = t23_log.unarchive([r["id"] for r in archived])
    check("★★ 误判可以恢复（unarchive）", restored == 3, f"实际 {restored} 条")
    check("★★ 恢复后确实回到可检索状态",
          len([r for r in t23_log.query_recent(limit=50) if r.get("archived")]) == 0)
    check("★★ unarchive 同时清掉处置状态（否则 _pending 仍会跳过）",
          all(
              not (r.get("meta") or {}).get("consolidation_disposition")
              for r in t23_log.query_recent(limit=50)
              if r["id"] in {x["id"] for x in archived}
          ))

    # ---- 门槛设 0 = 关闭（可独立开关）
    saved = config.CONSOLIDATE_MIN_CONTENT_SCORE
    try:
        config.CONSOLIDATE_MIN_CONTENT_SCORE = 0.0
        off_db = TMP_DIR / "t23_off.db"
        off_log = LogStore(off_db)
        off_cond = CondensedStore(off_db)
        off_stream = MemoryStream(log_store=off_log, embedder=MockEmbedder())
        for i in range(3):
            off_stream.write(NOISE, "user_msg", session_id="s", importance=0.03,
                             timestamp=(base23 + timedelta(seconds=i)).isoformat(
                                 timespec="milliseconds"))
        off_report = Consolidator(
            log_store=off_log, condensed_store=off_cond,
            embedder=MockEmbedder(), llm_client=StubLLM([GOOD_OUTPUT]),
        ).consolidate_recent(mark=True)
        check("★ 门槛设 0 → 关闭选择性巩固（一条都不归档）",
              off_report.archived == 0, f"实际归档 {off_report.archived} 条")
    finally:
        config.CONSOLIDATE_MIN_CONTENT_SCORE = saved

    # ============================================================ T2.7 脱钩
    section("12. ★★ T2.7 巩固后脱钩 + 验收第 5 条（开关独立、切换不破坏数据）")

    unhook_db = TMP_DIR / "unhook.db"
    unhook_log = LogStore(unhook_db)
    unhook_cond = CondensedStore(unhook_db)
    unhook_stream = MemoryStream(log_store=unhook_log, embedder=MockEmbedder())
    base12 = datetime(2026, 10, 18, 9, 0, tzinfo=timezone.utc)

    def _add_batch(texts, hour):
        for i, text in enumerate(texts):
            unhook_stream.write(
                text, "user_msg", session_id="s",
                timestamp=(base12 + timedelta(hours=hour, seconds=i)).isoformat(
                    timespec="milliseconds"))

    def _consolidate(unhook: bool):
        config.CONSOLIDATE_UNHOOK_ENABLED = unhook
        return Consolidator(
            log_store=unhook_log, condensed_store=unhook_cond,
            embedder=MockEmbedder(), llm_client=StubLLM([GOOD_OUTPUT]),
        ).consolidate_recent(mark=True)

    BATCH_A = ["我决定以后每天先做三道难题再刷基础题。", "这样效率会比现在高很多，不至于一直卡着不动。",
               "之前就是基础题做太多，难题一直不敢碰。"]
    BATCH_B = ["我决定每天先跑步再背单词。", "这样身体和记忆都能顾上，比熬夜强。",
               "上个月连着熬夜，白天脑子完全转不动。"]

    _add_batch(BATCH_A, 0)
    rep_a = _consolidate(False)
    check("★ 脱钩**关**：原始记录**不归档**",
          rep_a.unhooked == 0 and rep_a.marked == 3,
          f"实际 unhooked={rep_a.unhooked} marked={rep_a.marked}")

    _add_batch(BATCH_B, 3)
    rep_b = _consolidate(True)
    check("★★ 脱钩**开**：巩固成功后原始记录**自动归档**",
          rep_b.unhooked == 3 and rep_b.marked == 3,
          f"实际 unhooked={rep_b.unhooked} marked={rep_b.marked}")

    rows12 = unhook_log.query_recent(limit=100)
    archived12 = [r for r in rows12 if r.get("archived")]
    check("★★ 归档的**只有第二批**（开关是独立生效的，不是全量）",
          len(archived12) == 3 and all("跑步" in r["content"] or "熬夜" in r["content"]
                                       or "身体" in r["content"] for r in archived12),
          f"实际 {[r['content'][:8] for r in archived12]}")

    # ★★ 验收第 5 条：切换不破坏数据
    check("★★ 切换开关后 **L0 一条没丢**（6 条都在）", len(rows12) == 6,
          f"实际 {len(rows12)} 条")
    check("★★ 切换开关后 **L2 摘要都在**（两批各出一张）",
          unhook_cond.count() == 2, f"实际 {unhook_cond.count()} 张")

    # ★★★ 关键：脱钩之后**下钻仍然能查到原文**（T2.6 和 T2.7 的耦合）
    #
    # 如果 `retrieve_layered` 下钻时不传 `include_archived=True`，
    # 脱钩一开就再也翻不回原话 —— 那脱钩就不敢做（摘要是"假设"，可能不准）。
    from memory.retrieval import Retriever as _Retriever

    retriever12 = _Retriever(log_store=unhook_log, embedder=MockEmbedder())
    regular = retriever12.retrieve("每天先跑步再背单词", top_k=5)
    regular_contents = [str(h.get("content") or "") for h in regular]
    check("★★ 常规检索**不命中**已归档的原文（脱钩生效）",
          not any("跑步" in c for c in regular_contents),
          f"实际命中 {[c[:14] for c in regular_contents]}")

    drilled = retriever12.retrieve(
        "每天先跑步再背单词", top_k=5, include_archived=True)
    drilled_contents = [str(h.get("content") or "") for h in drilled]
    check("★★★ 但**显式要求归档**时能查到（下钻路径靠这个翻回原话）",
          any("跑步" in c for c in drilled_contents),
          f"实际命中 {[c[:14] for c in drilled_contents]}")

    # 恢复现场
    config.CONSOLIDATE_UNHOOK_ENABLED = False
    restored12 = unhook_log.unarchive([r["id"] for r in archived12])
    check("★ 脱钩可逆（unarchive 一次全恢复）", restored12 == 3, f"实际 {restored12} 条")

    # ------------------------------------------------------------ 13
    section("13. ★★ T2.2 跨会话聚类：不同会话的相似材料聚成簇")
    from memory import clustering
    from memory.consolidator import Consolidator as ClusterConsolidator
    from memory.memory_stream import MemoryStream as ClusterStream
    from store.condensed_store import CondensedStore as ClusterCondensed
    from store.log_store import LogStore as ClusterLogStore

    class KeywordEmbedder:
        """确定性的小向量：按关键词命中，方便测"聚/不聚"。"""

        dims = ("某门课", "跑步", "吃饭")

        def embed(self, text: str) -> list[float]:
            value = str(text or "")
            return [1.0 if key in value else 0.0 for key in self.dims]

    cluster_db = TMP_DIR / "clustering.db"
    if cluster_db.exists():
        cluster_db.unlink()
    cluster_log = ClusterLogStore(cluster_db)
    cluster_cond = ClusterCondensed(cluster_db)
    keyword = KeywordEmbedder()
    cluster_stream = ClusterStream(log_store=cluster_log, embedder=keyword)
    base13 = datetime(2026, 10, 19, 9, 0, tzinfo=timezone.utc)
    samples13 = [
        ("A", "某门课还是不会，看到题就懵", 0.8),
        ("B", "某门课这块我还是不行", 0.8),
        ("C", "我决定以后每天跑步五公里", 0.7),
        ("D", "我决定每天跑步，先坚持一个月", 0.7),
        ("F", "今天吃什么好", 0.2),
        ("F", "中午吃饭随便对付一下", 0.2),
    ]
    for offset, (session, text, importance) in enumerate(samples13):
        cluster_stream.write(
            text, "user_msg", session_id=session, importance=importance,
            timestamp=(base13 + timedelta(seconds=offset)).isoformat(
                timespec="milliseconds"
            ),
        )

    all_records = cluster_log.query_recent(limit=50)
    clusters = clustering.cluster_records(
        all_records, keyword, distance_threshold=0.1, backend="greedy"
    )
    selected = clustering.cross_session_clusters(clusters)
    check("★★ 语义相近的跨会话记录被聚到同一簇",
          any(len({r["session_id"] for r in c.records}) >= 2 for c in clusters),
          f"簇大小={[c.size for c in clusters]}")
    check("★★ 只有**跨会话**的簇被选中（同会话的吃饭簇不算）",
          len(selected) == 2,
          f"选中 {len(selected)} 个：{[c.session_ids() for c in selected]}")
    check("★ 不同语义没有被硬凑到一簇",
          all(not ({"A", "B"} & set(c.session_ids()) and {"C", "D"} & set(c.session_ids()))
              for c in selected),
          f"选中={[c.session_ids() for c in selected]}")

    cluster_report = ClusterConsolidator(
        log_store=cluster_log, condensed_store=cluster_cond,
        embedder=keyword, llm_client=StubLLM([GOOD_OUTPUT]),
    ).consolidate_cross_session(mark=True, backend="greedy")
    check("★★ 巩固报告记录跨会话簇数", cluster_report.cross_session_clusters == 2,
          f"实际 {cluster_report.cross_session_clusters}")
    check("★★ 跨会话簇真的生成了卡", cluster_report.cards >= 2,
          f"实际 {cluster_report.cards} 张")
    check("★★ 跨会话簇的原始记录被标记已巩固", cluster_report.marked == 4,
          f"实际 {cluster_report.marked} 条")

    marked_sessions = {
        r["session_id"] for r in cluster_log.query_recent(limit=50)
        if r.get("consolidated")
    }
    check("★★ 两个会话的记录都被这次聚类消费（不是只标记一个会话）",
          {"A", "B", "C", "D"} <= marked_sessions,
          f"实际 {marked_sessions}")

    # 失败时不许标记（T2.2 也要守住 P0-2 那条底线）
    fail_db = TMP_DIR / "clustering_fail.db"
    if fail_db.exists():
        fail_db.unlink()
    fail_log = ClusterLogStore(fail_db)
    fail_cond = ClusterCondensed(fail_db)
    fail_stream = ClusterStream(log_store=fail_log, embedder=keyword)
    for offset, (session, text, _) in enumerate(samples13[:4]):
        fail_stream.write(
            text, "user_msg", session_id=session, importance=0.8,
            timestamp=(base13 + timedelta(seconds=offset)).isoformat(
                timespec="milliseconds"
            ),
        )
    fail_consolidator = ClusterConsolidator(
        log_store=fail_log, condensed_store=fail_cond,
        embedder=keyword, llm_client=StubLLM([]),
    )

    class FailingExtractor:
        def extract_cards(self, *args, **kwargs):
            raise RuntimeError("模拟提取失败")

    fail_consolidator.extractor = FailingExtractor()
    fail_report = fail_consolidator.consolidate_cross_session(mark=True, backend="greedy")
    check("★★ 聚类提取失败时如实报错", bool(fail_report.errors),
          str(fail_report.errors))
    check("★★ 失败时**不**标记材料（P0-2）", fail_report.marked == 0,
          f"实际 {fail_report.marked} 条")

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
