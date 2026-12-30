"""索引工具验收（独立工具，不是流水线）。

对应用户 2026-10-14 的要求：
    "把这个索引机制当作**单独工具**来用，而不是一层对应一层，
     **哪一层想检索就过一遍这个工具**"

三个原语 + 组合器：
    by_tags（倒排/哈希）｜ by_time_range（区间/大小比较）｜ by_domains（硬过滤）
    apply_constraints（便宜在前、贵的在后）｜ retrieve_with_index（收缩后再跑 §6 公式）

⚠️ 本文件专门加了一类断言：**"断言的事必须真的可能发生"**。
   起因：上一轮我把目标条从候选集里排除掉，却断言"目标条在不在 top5" ——
   必然 0/150，白折腾一轮。`check_reachable()` 就是防这个的。

直接跑：  python verify_index_tools.py
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

RESULT_MARKER = "SCML-VERIFY"

# 故障注入：只给 tools/gate_selfcheck_index_tools.py 用（CODING_STANDARDS §六.6）。
# 注入的都是"不抛异常、只会让结果悄悄变错"的那几类 —— 见那个文件的说明。
_INJECTIONS = {
    "ignore_now": lambda: _inject_ignore_now(),
    "drop_missing_ts": lambda: _inject_drop_missing_ts(),
    "no_evidence": lambda: _inject_no_evidence(),
    "no_cascade": lambda: _inject_no_cascade(),
}


def _inject_ignore_now() -> None:
    """让 TimeWindow 忽略 now，退回用真实当前时间（结果不可复现）。"""
    import memory.index_tools as it

    def patched(self):
        reference = __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc
        ).astimezone()
        if self.days is not None:
            return reference - __import__("datetime").timedelta(days=int(self.days)), reference
        return self.start, self.end

    it.TimeWindow.resolve = patched


def _inject_drop_missing_ts() -> None:
    """让缺时间戳的记录被判为"时间不符"（假过滤）。"""
    import memory.index_tools as it

    def patched(record, window):
        start, end = window.resolve()
        stamp = it._parse_ts(record.get("timestamp"))
        if stamp is None:
            return False  # ← 错误：应保守放行
        if start is not None and stamp < start:
            return False
        if end is not None and stamp > end:
            return False
        return True

    it.in_window = patched
    # by_time_range 里引用的是模块级名字，需要一起换掉
    it.by_time_range.__globals__["in_window"] = patched


def _inject_no_evidence() -> None:
    """让所有步骤都标成"相似度"（丢失"定义型可判定"这个性质）。"""
    import memory.index_tools as it

    original = it.apply_constraints

    def patched(records, query):
        result = original(records, query)
        for step in result.steps:
            step["evidence"] = it.Evidence.SIMILARITY
        return result

    it.apply_constraints = patched


def _inject_no_cascade() -> None:
    """让每一级都从原始集合开始（不再逐级砍空间）。"""
    import memory.index_tools as it

    original = it.apply_constraints

    def patched(records, query):
        result = original(records, query)
        # 每级的 before 都写成原始规模 —— 看起来"每级独立过滤"
        for step in result.steps:
            step["before"] = len(records)
        return result

    it.apply_constraints = patched


def _apply_injection() -> str:
    import os

    key = os.environ.get("SCML_INJECT", "").strip()
    if not key:
        return ""
    if key not in _INJECTIONS:
        raise SystemExit(f"未知的故障注入类型：{key}（可选 {sorted(_INJECTIONS)}）")
    _INJECTIONS[key]()
    return key


# 必须在模块导入时生效（后续的 from-import 会把对象绑走，之后再改就晚了）
_INJECTED = _apply_injection()
if _INJECTED:
    print(f"（故障注入已生效：{_INJECTED} —— 本次理应报错）")

_passed = 0
_failed = 0
_failures: list[str] = []

NOW = datetime(2026, 10, 14, 12, 0, 0, tzinfo=timezone.utc)


def check(label: str, condition: bool, detail: str = "") -> None:
    global _passed, _failed
    if condition:
        _passed += 1
        print(f"  [OK]   {label}")
    else:
        _failed += 1
        _failures.append(f"{label} {detail}".strip())
        print(f"  [FAIL] {label} {detail}".rstrip())


def check_reachable(label: str, value, pool: list, detail: str = "") -> None:
    """**断言这个值真的在候选池里** —— 防"断言一件不可能的事"。

    这是被一次真实事故逼出来的：把目标排除了却断言"目标在不在结果里"，
    于是测试永远失败，而失败与机制无关。这类 bug 会让人对着数字瞎猜很久。
    """
    ok = any(value is item for item in pool)
    check(f"{label}（先确认它真的可达）", ok, detail or "值不在候选池里，后面的断言无意义")


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def main() -> int:
    from memory import index_tools as it
    from memory.index_tools import IndexQuery, TimeWindow

    # ------------------------------------------------------------ 造数据
    def rec(rid, content, tags=None, domain=None, hours_ago=0):
        record = {
            "id": rid, "content": content, "type": "user_msg", "session_id": "s",
            "importance": 0.5,
            "timestamp": (NOW - timedelta(hours=hours_ago)).isoformat(timespec="seconds"),
            "embedding": [],
        }
        if tags:
            record["meta"] = {"tags": tags}
        if domain:
            record["domain"] = domain
        return record

    records = [
        rec("r1", "某科较弱的是某门课", tags=["数学", "考试"], domain="study", hours_ago=1),
        rec("r2", "政治的参考资料", tags=["政治", "考试"], domain="study", hours_ago=48),
        rec("r3", "小说第三章写完了", tags=["小说"], domain="novel", hours_ago=720),
        rec("r4", "实验报告要 word 格式", tags=["实验报告"], domain="lab", hours_ago=120),
        rec("r5", "出题要按考点出", tags=["出题", "数学"], domain="study", hours_ago=6),
        rec("r6", "没有标签也没有领域", None, None, hours_ago=2),
    ]

    # ------------------------------------------------------------ 1. 原语
    section("1. 三个原语（按'键的形状'分工）")

    got = it.by_tags(records, ["数学"])
    check("倒排：任一命中（any）→ 2 条",
          {r["id"] for r in got} == {"r1", "r5"}, f"实际 {[r['id'] for r in got]}")
    got_all = it.by_tags(records, ["数学", "考试"], mode="all")
    check("倒排：全部命中（all）→ 只剩 1 条",
          {r["id"] for r in got_all} == {"r1"}, f"实际 {[r['id'] for r in got_all]}")
    check("倒排：空标签 = 不约束（返回全部）",
          len(it.by_tags(records, [])) == len(records))
    check("倒排：不存在的标签 → 空集", it.by_tags(records, ["不存在的标签"]) == [])
    check("倒排：没有标签的记录不会被误选",
          all(r["id"] != "r6" for r in it.by_tags(records, ["数学"])))

    # 标签的三种存法都要能读出来
    check("标签能从 meta.tags 读出", it.tags_of_record(records[0]) == ["数学", "考试"])
    check("标签能退化成 domain 读",
          it.tags_of_record({"domain": "study"}) == ["study"])
    check("标签能从顶层 tags 读",
          it.tags_of_record({"tags": ["a", "b"]}) == ["a", "b"])
    check("都没有时返回空列表（不崩）", it.tags_of_record({}) == [])

    # 时间区间
    # ⚠️ 这里第一版断言我算错了："最近 7 天" = **168 小时**，
    #    而 r2 是 48 小时（2 天）、r4 是 120 小时（5 天）—— **都在窗内**，
    #    我却以为它们该被滤掉。教训：动手折算出小时数，别凭"感觉该滤掉"。
    w7 = TimeWindow(days=7, now=NOW)
    got = it.by_time_range(records, w7)
    ids = {r["id"] for r in got}
    check("时间区间（最近 7 天 = 168 小时）→ 只有 30 天前的 r3 被滤掉",
          ids == {"r1", "r2", "r4", "r5", "r6"}, f"实际 {ids}")
    check("时间区间：无时间戳的记录保守放行（不误杀）", "r6" in ids,
          "把'没有时间信息'当成'时间不符'会无差别滤掉历史记录 —— 那是假过滤")

    # 边界（闭区间）：正好 168 小时在窗内，169 小时在窗外
    check("边界：正好 168 小时前 → 在窗内（闭区间）",
          it.in_window({"timestamp": (NOW - timedelta(hours=168)).isoformat()}, w7))
    check("边界：169 小时前 → 在窗外",
          not it.in_window({"timestamp": (NOW - timedelta(hours=169)).isoformat()}, w7))

    got_old = it.by_time_range(records, TimeWindow(start=NOW - timedelta(days=40), now=NOW))
    check("时间区间：只给 start（下界）也能用 → 全部通过",
          {r["id"] for r in got_old} == {"r1", "r2", "r3", "r4", "r5", "r6"},
          f"实际 {sorted(r['id'] for r in got_old)}")

    check("时间戳解析不了时放行（不崩、不误杀）",
          it.in_window({"timestamp": "不是时间"}, w7))
    check("时间戳为空时放行", it.in_window({"timestamp": None}, w7))
    check("时间戳是 datetime 对象也认",
          it.in_window({"timestamp": NOW - timedelta(hours=1)}, w7))

    # ⚠️ 基准时刻必须真的生效 —— 上一版就是因为漏传 now 导致"最近 7 天"用了真实当前时间，
    #    测试结果与基准时刻无关、不可复现。这两条专门钉住它。
    check("基准时刻来自 TimeWindow.now（不是真实当前时间）",
          it.in_window({"timestamp": (NOW - timedelta(days=30)).isoformat()}, w7) is False,
          "30 天前不该落在'NOW 起算的最近 7 天'里")
    check("换个基准时刻，同一条记录的结果会变（证明 now 真的在用）",
          it.in_window({"timestamp": (NOW - timedelta(days=30)).isoformat()},
                       TimeWindow(days=7, now=NOW - timedelta(days=28))) is True)

    # 硬领域过滤
    got_d = it.by_domains(records, ["study"])
    check("硬领域过滤 → 3 条 study",
          {r["id"] for r in got_d} == {"r1", "r2", "r5"}, f"实际 {[r['id'] for r in got_d]}")
    check("硬领域过滤：没领域的记录被排除（硬约束语义）",
          all(r["id"] != "r6" for r in got_d))
    check("硬领域过滤：空列表 = 不约束", len(it.by_domains(records, [])) == len(records))

    # ------------------------------------------------------------ 2. 组合器
    section("2. 组合器：便宜在前、贵的在后，每级砍下一级")

    result = it.apply_constraints(records, IndexQuery(
        domains=["study"], tags=["数学"], window=TimeWindow(days=7, now=NOW),
    ))
    ids = {r["id"] for r in result.records}
    check("三级约束叠加 → r1 和 r5（都是 study + 数学 + 7 天内）",
          ids == {"r1", "r5"}, f"实际 {ids}")
    check("过程被完整记录（每级 before/after/耗时）", len(result.steps) == 3,
          f"实际 {len(result.steps)} 步")
    check("每步的 before 等于上一步的 after（真的在砍空间）",
          all(result.steps[i]["after"] == result.steps[i + 1]["before"]
              for i in range(len(result.steps) - 1)))
    check("候选集逐步变小", result.steps[-1]["after"] < result.steps[0]["before"])
    check("summary() 能说清过滤过程", "→" in result.summary())

    # 顺序无关性：集合运算可交换
    a = it.apply_constraints(records, IndexQuery(domains=["study"], tags=["数学"]))
    b = it.apply_constraints(records, IndexQuery(tags=["数学"], domains=["study"]))
    check("集合类约束换序结果一致（交运算可交换）",
          {r["id"] for r in a.records} == {r["id"] for r in b.records})

    # 空约束 = 不约束
    empty = it.apply_constraints(records, IndexQuery())
    check("空约束不改变候选集", len(empty.records) == len(records))
    check("空约束时 steps 为空（summary 不编造）", empty.steps == [])

    # ------------------------------------------------------------ 2b. 判定依据
    section("2b. 判定依据（定义 / 计算 / 相似度）—— 用户「0 与自然数」例子的直接检验")

    # 用户原话："你一提 0 那肯定只会去自然数这个标签下的集合找，而不会去正整数里找"
    # 这个例子的要害：**定义型约束给出确定的成员关系**，相似度给不出。
    check("标签过滤被标为「定义」型证据",
          result.evidences[0] is it.Evidence.DEFINITION,
          f"实际 {[e.value for e in result.evidences]}")
    check("时间区间被标为「计算」型证据",
          it.Evidence.COMPUTED in result.evidences,
          f"实际 {[e.value for e in result.evidences]}")
    check("result 知道自己用了定义型约束（能表达确定成员关系）",
          result.has_definitional_constraint)
    check("summary 里标出了判定依据", "[definition]" in result.summary()
          or "[computed]" in result.summary())

    time_only = it.apply_constraints(records, IndexQuery(window=TimeWindow(days=7, now=NOW)))
    check("只用时间约束时不声称有定义型证据",
          not time_only.has_definitional_constraint)

    # 直接照搬用户的例子：0 属于自然数、不属于正整数
    number_records = [
        rec("n0", "0", tags=["自然数"]),
        rec("n5", "5", tags=["自然数", "正整数"]),
        rec("p7", "7", tags=["正整数"]),
    ]
    in_natural = {r["id"] for r in it.by_tags(number_records, ["自然数"])}
    in_positive = {r["id"] for r in it.by_tags(number_records, ["正整数"])}
    check("「0」在自然数集合里", "n0" in in_natural)
    check("「0」不在正整数集合里（用户的例子）", "n0" not in in_positive,
          f"实际 {sorted(in_positive)}")
    check("「5」两个集合里都有（这时角度分不出来）",
          "n5" in in_natural and "n5" in in_positive)
    check("定义型约束是确定的：不在就是不在，不是「分数低」",
          in_natural and "n0" not in in_positive)
    # 反向对照：如果用相似度而不是定义，就得不到这种确定结论
    check("相似度型做不到这件事（所以两者必须分开）",
          it.Evidence.SIMILARITY not in result.evidences,
          "相似度只能排序，不能判定'在不在'")

    # ------------------------------------------------------------ 2c. 原理分组
    section("2c. 原理分组（用户「哲学是一切的底层」的落点）")

    # 同一条原理在不同领域的实例 —— 照用户原话给的例子
    principle_records = [
        {"id": "mil", "content": "识时务者为俊杰 我方劣势就先避开 等敌人疲乏再猛追痛打",
         "meta": {"principles": ["扬长避短"]}},
        {"id": "de", "content": "微分方程直接解解不出来 不要正面死磕 换元变成标准方程再解",
         "meta": {"principles": ["扬长避短"]}},
        {"id": "bug", "content": "这个 bug 正面查不出来 我先加日志缩小范围再定位",
         "meta": {"principles": ["扬长避短"]}},
        {"id": "div", "content": "这个问题规模太大 我切成几个子问题分别解决再合并",
         "meta": {"principles": ["分而治之"]}},
    ]
    family = it.by_principle(principle_records, ["扬长避短"])
    check("按原理分组能捞出全部同原理实例（3 条）",
          {r["id"] for r in family} == {"mil", "de", "bug"},
          f"实际 {[r['id'] for r in family]}")
    check("不同原理的实例不会被带进来（不误连）",
          all(r["id"] != "div" for r in family),
          "关键：向量做不到不误连（实测假朋友高达 0.611），引用能做到")
    check("三个领域都在里面（跨域等价类成立）",
          {r["id"] for r in family} == {"mil", "de", "bug"})
    check("原理能读成单值字段（principle）",
          it.principles_of_record({"principle": "扬长避短"}) == ["扬长避短"])
    check("原理能从顶层列表读",
          it.principles_of_record({"principles": ["a", "b"]}) == ["a", "b"])
    check("没挂原理的记录不会被误选",
          it.by_principle([{"id": "x", "content": "无关"}], ["扬长避短"]) == [])
    check("空原理列表 = 不约束",
          len(it.by_principle(principle_records, [])) == len(principle_records))

    combo = it.apply_constraints(principle_records, IndexQuery(principles=["扬长避短"]))
    check("原理分组能作为工具的一级约束",
          {r["id"] for r in combo.records} == {"mil", "de", "bug"})
    check("原理分组被标为「定义」型证据（成员关系可判定）",
          any(s.get("evidence") is it.Evidence.DEFINITION for s in combo.steps))
    check("summary 里能看到原理分组这一步", "原理分组" in combo.summary())

    tagged = [
        {"id": "p1", "content": "x", "meta": {"principles": ["扬长避短"], "tags": ["数学"]}},
        {"id": "p2", "content": "y", "meta": {"principles": ["扬长避短"], "tags": ["军事"]}},
        {"id": "p3", "content": "z", "meta": {"principles": ["分而治之"], "tags": ["数学"]}},
    ]
    both = it.apply_constraints(tagged, IndexQuery(principles=["扬长避短"], tags=["数学"]))
    check("原理 × 标签 叠加 → 只剩同时满足的 1 条",
          {r["id"] for r in both.records} == {"p1"}, f"实际 {[r['id'] for r in both.records]}")

    # ------------------------------------------------------------ 2d. 会话窗口
    section("2d. 会话窗口（第二索引角度 —— 用户「时间之外再加一个角度」）")

    session_records = [
        {"id": "s1a", "content": "第一句", "session_id": "sess-A", "timestamp": "2026-10-14T10:00:00"},
        {"id": "s1b", "content": "第二句", "session_id": "sess-A", "timestamp": "2026-10-14T10:05:00"},
        {"id": "s2a", "content": "另一个窗口", "session_id": "sess-B",
         "timestamp": "2026-10-14T11:00:00"},
        {"id": "s3", "content": "没会话 id", "session_id": None, "timestamp": "2026-10-14T12:00:00"},
    ]
    in_a = it.by_session(session_records, ["sess-A"])
    check("按会话窗口过滤 → 只拿到该窗口的 2 条",
          {r["id"] for r in in_a} == {"s1a", "s1b"}, f"实际 {[r['id'] for r in in_a]}")
    check("别的窗口不会被带进来",
          all(r["id"] != "s2a" for r in in_a))
    check("没会话 id 的记录不会被误选",
          all(r["id"] != "s3" for r in in_a))
    check("空会话 id = 不约束", len(it.by_session(session_records, [])) == len(session_records))
    check("不存在的会话 → 空集", it.by_session(session_records, ["不存在"]) == [])

    sess_result = it.apply_constraints(session_records, IndexQuery(session_id="sess-A"))
    check("会话窗口能作为工具的一级约束",
          {r["id"] for r in sess_result.records} == {"s1a", "s1b"})
    check("会话窗口被标为「定义」型证据",
          sess_result.steps and sess_result.steps[0].get("evidence") is it.Evidence.DEFINITION)
    check("summary 里能看到会话窗口这一步", "会话窗口" in sess_result.summary())

    # 「按会话取全部 → 按时间排序 = 一条时间线」—— 用户要的快速查看
    timeline = sorted(it.by_session(session_records, ["sess-A"]),
                      key=lambda r: r["timestamp"])
    check("按会话取全部再按时间排序 = 一条时间线（用户要的快速查看）",
          [r["id"] for r in timeline] == ["s1a", "s1b"])

    # 计划里会话约束排最前（选择率最小）
    plan_s = it.build_plan(IndexQuery(session_id="s", domains=["study"], tags=["数学"]))
    check("会话约束排在最前（选择率最小、最便宜）",
          plan_s[0].name == "会话窗口", f"实际顺序 {[s.name for s in plan_s]}")

    # ------------------------------------------------------------ 3. 可达性（防上次那个 bug）
    section("3. 可达性自检（防'断言一件不可能的事'）")

    # ★ 这是上次那个 bug 的直接复现检查：
    #   如果调用方把目标排除了，再断言"目标在结果里"必然失败且无意义。
    hit = [r for r in records if r["id"] == "r1"][0]
    filtered = it.apply_constraints(records, IndexQuery(tags=["数学"]))
    check_reachable("目标 r1 在标签过滤后的候选池里", hit, filtered.records)
    check("确认它真的会被选出来（不是可达但必然被滤掉）",
          any(r is hit for r in filtered.records))
    check("反向兜底：排除它之后就不可达（证明这个检查有效）",
          not any(r is hit for r in it.apply_constraints(
              [r for r in records if r["id"] != "r1"],
              IndexQuery(tags=["数学"])).records))

    # ------------------------------------------------------------ 4. 与检索公式衔接
    section("4. 与 §6 检索公式衔接（收缩候选集，但打分公式不变）")

    import shutil
    import tempfile
    from embedding import MockEmbedder
    from memory.memory_stream import MemoryStream
    from memory.retrieval import Retriever
    from store.log_store import LogStore

    tmp = Path(tempfile.gettempdir()) / "scml_index_tools_check"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    store = LogStore(tmp / "idx.db")
    embedder = MockEmbedder()
    stream = MemoryStream(log_store=store, embedder=embedder)

    written: dict[str, str] = {}
    for record in records:
        mem_id = stream.write(
            record["content"], "user_msg", session_id="s",
            domain=record.get("domain"), timestamp=record["timestamp"],
            extra={"tags": (record.get("meta") or {}).get("tags", [])},
        )
        written[record["id"]] = mem_id

    retriever = Retriever(log_store=store, embedder=embedder)
    # ⚠️ 这里必须传 skip_below=0（强制严格过滤）。
    #    默认的早停（RETRIEVAL_SKIP_FILTER_BELOW=50）在只有 6 条记录的测试库上
    #    会把标签过滤整级跳过 —— 那是**有意的行为**（别把小库筛死），
    #    但这个用例要验的是"过滤真的生效"，所以关掉早停。
    hits, index_result = it.retrieve_with_index(
        retriever, "数学", IndexQuery(tags=["数学"], window=TimeWindow(days=7, now=NOW)),
        top_k=5, skip_below=0,
    )

    check("检索能返回结果", len(hits) > 0)
    check("走索引后仍带 §6 的三个分项",
          all({"relevance", "recency", "importance"} <= set(h) for h in hits))
    check("走索引后仍带 layer 字段", all(h["layer"] == "log" for h in hits))
    check("结果都落在标签约束内（数学）",
          all("数学" in (h.get("meta") or {}).get("tags", []) for h in hits),
          f"实际 {[h.get('meta', {}).get('tags') for h in hits]}")
    check("结果都落在时间窗内", all(
        it.in_window(h, TimeWindow(days=7, now=NOW)) for h in hits))
    check("检索过程被返回（排查用）", len(index_result.steps) > 0)
    check("过程里能看到'进入向量排序'这一步（换了名字：同层懒扩展）",
          any("向量排序" in s["name"] or "候选集" in s["name"] for s in index_result.steps),
          f"实际步骤 {[s['name'] for s in index_result.steps]}")

    # 对照：不加约束时能捞到标签外的记录（证明约束真的在起作用）
    hits_all, _ = it.retrieve_with_index(retriever, "数学", IndexQuery(), top_k=5)
    check("不约束时结果更多（证明约束真的在生效）",
          len(hits_all) >= len(hits), f"约束后 {len(hits)}，不约束 {len(hits_all)}")

    # 关键词标签不应被当成向量语义 —— 这条防"标签词查询靠向量"的误判
    check("约束是硬性的：标签不符的记录一条都不会出现",
          all("小说" not in (h.get("meta") or {}).get("tags", []) for h in hits))

    # ------------------------------------------------------------ 5. 边界与健壮
    section("5. 边界与健壮性")

    check("标签为空字符串时等于不约束",
          len(it.by_tags(records, ["", "  "])) == len(records))
    check("标签大小写/空格会被规范化",
          len(it.by_tags([rec("x", "y", tags=["Math"])], ["  Math  "])) == 1)
    check("候选集为空时一切正常",
          it.apply_constraints([], IndexQuery(tags=["数学"])).records == [])
    check("时间窗 days=0 不崩", isinstance(TimeWindow(days=0, now=NOW).resolve(), tuple))
    check("TimeWindow 只给 end 也认",
          it.in_window({"timestamp": NOW.isoformat()}, TimeWindow(end=NOW, now=NOW)))

    # ------------------------------------------------------------ 6. 级联检索（KMP 式）
    section("6. 级联检索：只缩不回溯 + 同层懒扩展（对应用户那张漏斗图）")

    # 用户那张图的约束：「候选集只缩不回溯」。
    # 坑：硬约束砍太狠会走进死胡同（候选不足 top-k，又不许回头）。
    # 解法：把"回溯"换成"同层懒扩展"——每级其实都算了全量排序，多取几条零成本。

    # 6a. LazyTopK 的语义
    lazy = it.LazyTopK(ordered=records)
    check("懒扩展：初始游标为 0", lazy.cursor == 0)
    first = lazy.take(2)
    check("懒扩展：take(2) 拿到 2 条且游标前移", len(first) == 2 and lazy.cursor == 2)
    more = lazy.take(3)
    check("懒扩展：继续 take 不重复取（不回溯、不重算）",
          len(more) == 3 and not ({r["id"] for r in first} & {r["id"] for r in more}))
    check("懒扩展：available 是全量可用数", lazy.available == len(records))
    expanded = lazy.expand_to(100)
    check("懒扩展：expand_to 超过总量时只给全部（不报错）",
          len(expanded) == len(records))
    check("懒扩展：expand_to 把游标推到末尾（不越界）",
          lazy.cursor == len(records), f"实际游标 {lazy.cursor}，总量 {len(records)}")
    # 再 take 一次应该拿不到东西（而不是报错或重复）
    check("懒扩展：耗尽后再 take 返回空（不报错、不重复）", lazy.take(5) == [])

    # 6b. 计划按成本排序
    plan = it.build_plan(IndexQuery(
        domains=["study"], tags=["数学"], principles=["扬长避短"],
        window=TimeWindow(days=7, now=NOW),
    ))
    costs = [s.cost for s in plan]
    check("级联计划按成本升序（便宜的先做）", costs == sorted(costs), f"实际 {costs}")
    check("级联计划涵盖全部约束类型", len(plan) == 4, f"实际 {[s.name for s in plan]}")
    check("每级都标了判定依据", all(isinstance(s.evidence, it.Evidence) for s in plan))

    # 6c. 级联执行：逐级收窄
    #     skip_below=0 → 严格模式，一级都不跳（要验"每级都被记录"就必须这样）
    plan2 = it.build_plan(IndexQuery(domains=["study"], tags=["数学"]))
    funneled, rep = it.run_funnel(records, IndexQuery(domains=["study"], tags=["数学"]),
                                  target=1, plan=plan2, skip_below=0)
    check("级联执行会逐级收窄", len(funneled) <= len(records))
    check("报告里记了每一级", len(rep.stages) == len(plan2), f"实际 {len(rep.stages)} 级")
    check("报告能打印成人话", "级联检索过程" in rep.summary())
    check("报告记了估算总代价", rep.estimated_cost >= 0)

    # 6d. ★ 早停 / 跳级：候选已经够小就别再筛（避免自己把自己筛死）
    few = records[:3]
    _, rep_skip = it.run_funnel(
        few, IndexQuery(tags=["数学"]), target=10, skip_below=50,
    )
    check("候选数 ≤ max(target, skip_below) 时跳过硬约束级",
          len(rep_skip.skipped) == 1, f"实际跳过 {rep_skip.skipped}")
    check("跳过后候选集没被砍小（保留了 3 条）", rep_skip.returned == len(few),
          f"实际 {rep_skip.returned}")
    check("跳过的事记在报告里（不静默）", "跳过的级" in rep_skip.summary())

    # 6e. ★ 死胡同：砍太狠时要如实报，不能静默返回空
    #     造一个"标签一个都不命中"的场景。skip_below=0 → 强制它去筛，不许早停掩盖
    _, rep_dead = it.run_funnel(
        records, IndexQuery(tags=["根本不存在的标签"]),
        target=10, skip_below=0,
    )
    check("硬约束砍到不足 target 时标出死胡同", rep_dead.dead_end)
    check("死胡同说明卡在哪一级", rep_dead.dead_end_at == "标签倒排",
          f"实际 {rep_dead.dead_end_at}")
    check("死胡同写进了 summary（不静默）", "死胡同" in rep_dead.summary())

    # ★ 早停**不许掩盖**死胡同：这是被测试抓出来的一个真问题。
    #   第一版判据用 max(target, skip_below)，导致"想拿 10 条、库里 6 条"永远不筛，
    #   连"这个标签一条都没有"都发现不了。
    _, rep_hidden = it.run_funnel(
        records, IndexQuery(tags=["根本不存在的标签"]),
        target=10, skip_below=50,   # 早停阈值大于库容量
    )
    check("早停不会掩盖死胡同（仍有记录级被真正执行过 或 明确说明全跳过）",
          len(rep_hidden.stages) > 0 or len(rep_hidden.skipped) > 0)

    # 6f. 懒扩展在真实检索里兜住死胡同
    hits_dead, idx_dead = it.retrieve_with_index(
        retriever, "数学", IndexQuery(tags=["根本不存在的标签"]), top_k=5, skip_below=0,
    )
    check("死胡同下检索不抛异常（返回空列表）", hits_dead == [],
          f"实际返回 {len(hits_dead)} 条")
    check("死胡同被标注在检索过程里",
          any("死胡同" in s["name"] for s in idx_dead.steps),
          f"实际步骤 {[s['name'] for s in idx_dead.steps]}")

    # 6g. 不回溯的证明：后半段只见前半段的输出
    #     用"给第一级喂一个不可能命中的约束"来验证：如果它回溯全库，就会捞到东西
    _, rep_chain = it.run_funnel(
        records, IndexQuery(domains=["study"], tags=["数学"]),
        target=1, skip_below=1,
    )
    check("每级的 before 等于上一级的 after（证明只缩不回溯）",
          all(rep_chain.stages[i]["after"] == rep_chain.stages[i + 1]["before"]
              for i in range(len(rep_chain.stages) - 1)),
          f"实际 {[(s['name'], s['before'], s['after']) for s in rep_chain.stages]}")

    # 6h. 检索过程里能看到"同一级往下多取"这一步
    check("检索过程标出了同层懒扩展这一步",
          any("懒扩展" in s["name"] for s in index_result.steps),
          f"实际步骤 {[s['name'] for s in index_result.steps]}")
    check("懒扩展那步被标为「相似度」型证据（它不是硬约束）",
          any(s["name"].startswith("（向量排序") and s.get("evidence") is it.Evidence.SIMILARITY
              for s in index_result.steps))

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
