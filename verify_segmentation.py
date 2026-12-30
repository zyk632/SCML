"""实测：分段阈值该取多少（用**有标注**的语料客观测，不靠猜）。

## 为什么要单独测这个

`SEGMENT_BREAK_DELTA` 的默认值如果只是"我拍的"，那它和"随便写个数"没区别。
分段是巩固的第一道工序，**切错了后面全错**（摘要卡会混着两个话题）。
所以这里造一批**带真实边界标注**的对话，客观算准确率/召回，再选阈值。

## 怎么保证"客观"

- 语料是我**按话题块拼**的，所以**每块的边界就是真值**（不靠人工判断）
- 阈值扫描：从 0.02 到 0.40，每个值都算 precision / recall / F1
- **不挑"最好看的那个"**：同时看它是不是落在一个**稳定的平台**上 ——
  只有一个点好、旁边就崩，说明那是过拟合，换批语料就失效

## ⚠️ 这个测试能证明什么、不能证明什么

能证明：**落差判据在结构清晰的话题切换上有效**，且能给出阈值的合理量级。
**不能证明**：真实语料上的最优值。真实对话的话题切换比这模糊得多，
而且本机小模型的分数被压得很扁 —— 所以必须有 `segmentation_calibration()`
在真实语料上再标一次。**这个结论我会明确写进文档，不给假确定性。**

直接跑：  python verify_segmentation.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

RESULT_MARKER = "SCML-VERIFY"

# 故障注入：只给 tools/gate_selfcheck_segmentation.py 用（CODING_STANDARDS §六.6）。
_INJECTIONS = {
    "no_idle_gap": lambda: _inject_no_idle_gap(),
    "no_max_size": lambda: _inject_no_max_size(),
    "delta_threshold_as_and": lambda: _inject_delta_threshold_as_and(),
    "never_segment": lambda: _inject_never_segment(),
}


def _inject_no_idle_gap() -> None:
    """关掉时间兜底 —— 隔了一夜的两句话会被并成一段。"""
    import config

    config.SEGMENT_IDLE_GAP_MINUTES = 10**9


def _inject_no_max_size() -> None:
    """关掉段长上限 —— 单段可以无限长。"""
    import config

    config.SEGMENT_MAX_SIZE = 0


def _inject_delta_threshold_as_and() -> None:
    """把判据 1 和判据 2 的"或"改回"且"（第一版的那个 bug）。

    后果：**阈值调大时反而漏掉真边界**（落差 0.986 的边界在阈值 0.99 下被漏掉）。
    """
    from memory import segmenter as seg

    original = seg.segment_records

    def patched(records, embedder=None, **kwargs):
        items = list(records)
        if not items:
            return []
        import config
        delta = kwargs.get("break_delta")
        if delta is None:
            delta = config.SEGMENT_BREAK_DELTA
        max_size = kwargs.get("max_segment_size")
        if max_size is None:
            max_size = config.SEGMENT_MAX_SIZE
        if embedder is None:
            from embedding import get_embedder
            embedder = get_embedder()
        vectors = seg._embed_all(items, embedder)
        sims = seg._adjacent_sims(vectors)
        out: list[seg.Segment] = []
        current = [items[0]]
        current_sims: list[float] = []

        for i in range(1, len(items)):
            sim_prev = sims[i - 2] if i >= 2 else None
            sim_now = sims[i - 1]
            reason = ""
            if sim_prev is not None:
                drop = sim_prev - sim_now
                baseline = (sum(current_sims) / len(current_sims)
                            if current_sims else sim_prev)
                # ← "且"（第一版的写法）
                if drop >= delta and sim_now < baseline:
                    reason = f"语义落差 {drop:.3f}"
            if not reason:
                gap = seg._gap_minutes(items[i - 1].get("timestamp"),
                                       items[i].get("timestamp"))
                if gap is not None and gap >= config.SEGMENT_IDLE_GAP_MINUTES:
                    reason = "时间间隔"
            if not reason and max_size > 0 and len(current) >= max_size:
                reason = "段已达上限"
            if reason:
                out.append(seg._close_segment(len(out), current, current_sims,
                                              sim_now, reason))
                current = [items[i]]
                current_sims = []
            else:
                current.append(items[i])
                current_sims.append(sim_now)
        out.append(seg._close_segment(len(out), current, current_sims, 0.0, "末尾"))
        for s in out:
            for r in s.records:
                r[seg.SEGMENT_FIELD] = s.index
        return out

    seg.segment_records = patched


def _inject_never_segment() -> None:
    """永远只返回一段（判据整体失效）。"""
    from memory import segmenter as seg

    def patched(records, embedder=None, **kwargs):
        items = list(records)
        if not items:
            return []
        for r in items:
            r[seg.SEGMENT_FIELD] = 0
        return [seg._close_segment(0, items, [], 0.0, "全部")]

    seg.segment_records = patched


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


# 语料：每个 list 是一个话题块 —— **块边界就是真值**
TOPIC_BLOCKS: list[list[str]] = [
    [  # 话题 1：微分方程
        "这道微分方程我直接解解不出来",
        "我试了换元把它变成标准方程",
        "变成标准形式之后就能套公式解了",
        "所以微分方程的难点是化成标准形式",
    ],
    [  # 话题 2：概率论
        "概率论里的条件概率我总是搞混",
        "贝叶斯公式和条件概率有什么区别",
        "全概率公式又是干什么用的",
        "概率论这块我需要多做题",
    ],
    [  # 话题 3：吃午饭
        "中午吃了红烧肉",
        "食堂的红烧肉太甜了",
        "下次还是点那个清蒸鱼吧",
    ],
    [  # 话题 4：考研计划
        "我的考研计划是十二月冲一波",
        "政治现在才开始背来得及吗",
        "英语单词每天要背多少个",
        "专业课的参考书你帮我列一下",
    ],
    [  # 话题 5：代码调试
        "这个 bug 我正面查不出来",
        "我加了日志把范围缩小了",
        "最后发现是缓存没清",
    ],
]


class StubEmbedder:
    """**人造语义向量**：同一话题内的文本向量一致，不同话题正交。

    为什么不直接用 MockEmbedder：它是**哈希**向量，无语义 ——
    拿它测"语义分段"等于测随机数，那是一条**假绿**断言。

    为什么不直接用 LocalEmbedder：**每进程加载要 ~15 秒**，
    门禁会被拖慢（批次 3 就这么超时过）。

    所以这里让"语义"变成**受控输入**：分段判据要处理的正是
    "相邻相似度落差"，而人造向量能精确控制落差。
    **这样测的是判据本身**，不是嵌入模型的能力 —— 后者该单独测
    （`verify_embedding_local.py` 已经在做，那才是真模型）。
    """

    def __init__(self, topic_of: dict[str, int]) -> None:
        self.topic_of = topic_of

    def embed(self, text: str) -> list[float]:
        from embedding import make_test_vector

        topic = self.topic_of.get(text, -1)
        return list(make_test_vector(f"话题主题向量-{topic}"))

    def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [self.embed(t) for t in texts]


def build_corpus(embedder) -> tuple[list[dict], set[int]]:
    """拼成语料，返回 `(记录列表, 真实边界位置集合)`。

    真实边界 = 每个话题块最后一条的下标（那一条和它后面那条之间是真边界）。
    """
    records: list[dict] = []
    truth: set[int] = set()
    index = 0
    for block_index, block in enumerate(TOPIC_BLOCKS):
        for text in block:
            records.append({
                "id": f"m{index}",
                "content": text,
                "embedding": list(embedder.embed(text)),
                "timestamp": f"2026-10-14T10:{index:02d}:00+08:00",
            })
            index += 1
        if block_index < len(TOPIC_BLOCKS) - 1:
            truth.add(index - 1)      # 这一块的最后一条之后是真边界
    return records, truth


def evaluate(records: list[dict], truth: set[int], embedder, delta: float) -> dict:
    """按给定阈值分段，算 precision / recall / F1。

    断点位置定义：第 i 条和第 i+1 条之间断开 → 断点记为 i。
    """
    from memory.segmenter import SEGMENT_FIELD, segment_records

    # 关掉时间兜底和长度上限，**只测语义落差判据**（否则分不清是谁切的）
    segments = segment_records(
        [dict(r) for r in records], embedder,
        break_delta=delta, max_segment_size=0,
    )
    # 段边界 = 每段最后一条的下标
    predicted: set[int] = set()
    for segment in segments[:-1]:
        last = segment.records[-1]
        predicted.add(int(str(last["id"]).lstrip("m")))

    tp = len(predicted & truth)
    precision = tp / len(predicted) if predicted else 0.0
    recall = tp / len(truth) if truth else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    return {
        "delta": delta, "precision": precision, "recall": recall, "f1": f1,
        "predicted": predicted, "truth": truth, "segments": len(segments),
    }


def main() -> int:
    # 建立"文本 → 话题号"的映射（人造语义的输入）
    topic_of: dict[str, int] = {}
    for topic_index, block in enumerate(TOPIC_BLOCKS):
        for text in block:
            topic_of[text] = topic_index
    embedder = StubEmbedder(topic_of)

    print("嵌入后端：StubEmbedder（人造语义向量 —— 同话题一致、异话题正交）")
    print("  ⚠️ 这里测的是**分段判据**，不是嵌入模型能力。")
    print("     真模型的能力由 verify_embedding_local.py 单独验（那才需要加载模型）。")

    records, truth = build_corpus(embedder)
    print(f"语料：{len(records)} 条，{len(TOPIC_BLOCKS)} 个话题块，"
          f"{len(truth)} 个真实边界")

    # ------------------------------------------------------------ 1. 基本行为
    section("1. 分段的基本行为")

    from memory.segmenter import SEGMENT_FIELD, segment_records

    # ⚠️ 段号是**就地写进传进去的那批记录**的（不复制）。
    #    所以这里必须先拿住那批副本，才能断言段号写到了哪儿 ——
    #    第一版断言原始 `records` 里有段号，但传进去的是 `dict(r)` 副本，于是失败。
    working = [dict(r) for r in records]
    segments = segment_records(working, embedder)
    check("返回了分段", len(segments) > 0)
    check("段号从 0 连续编号",
          [s.index for s in segments] == list(range(len(segments))))
    check("所有记录都被分配了段号（就地写在传入的那批记录上）",
          all(SEGMENT_FIELD in r for r in working),
          f"实际有 {sum(1 for r in working if SEGMENT_FIELD in r)}/{len(working)} 条带段号")
    check("段号之和等于总条数",
          sum(s.size for s in segments) == len(records),
          f"实际 {sum(s.size for s in segments)} vs {len(records)}")
    check("每条记录只属于一个段（段之间不重叠）",
          len({id(r) for s in segments for r in s.records}) == len(records))
    check("段内保持原始顺序（不重排）",
          [r["id"] for s in segments for r in s.records]
          == [r["id"] for r in records])
    check("每段都有凝聚度", all(0.0 <= s.cohesion <= 1.0 for s in segments))
    check("能打印成人话", "段 0" in segments[0].summary())

    # ------------------------------------------------------------ 2. 边界定位
    section("2. 边界定位：真值就是话题块的接缝")

    best = evaluate(records, truth, embedder, config_default())
    check("默认阈值能切出至少 1 个边界", len(best["predicted"]) >= 1,
          f"实际切出 {len(best['predicted'])} 个（真值 {len(truth)} 个）")
    check("默认阈值的 F1 明显高于随机",
          best["f1"] > 0.5,
          f"实际 F1={best['f1']:.3f}（precision={best['precision']:.3f} "
          f"recall={best['recall']:.3f}）")

    # ------------------------------------------------------------ 3. 阈值扫描
    section("3. 阈值扫描：找一个**落在平台上**的值，而不是最好看的点")

    results = [evaluate(records, truth, embedder, d)
               for d in [0.02, 0.04, 0.06, 0.08, 0.10, 0.12, 0.15, 0.20, 0.25, 0.30, 0.40]]

    print(f"\n  {'阈值':>6}{'切出':>6}{'命中':>6}{'准确率':>9}{'召回':>8}{'F1':>8}")
    for r in results:
        print(f"  {r['delta']:>6.2f}{len(r['predicted']):>6}{len(r['predicted'] & truth):>6}"
              f"{r['precision']:>9.3f}{r['recall']:>8.3f}{r['f1']:>8.3f}")

    good = [r for r in results if r["f1"] >= 0.99]
    check("存在能达到满分的阈值区间（说明判据在这批语料上有效）",
          len(good) >= 2,
          f"满分阈值有 {[r['delta'] for r in good]} —— "
          f"只有一个点满分是过拟合信号")

    if len(good) >= 2:
        # 取平台中点 —— 比取边界更稳（换批语料不会掉出去）
        plateau = [r["delta"] for r in good]
        mid = plateau[len(plateau) // 2]
        check(f"平台区间 [{min(plateau)}, {max(plateau)}] 足够宽",
              max(plateau) - min(plateau) >= 0.04,
              f"宽度 {max(plateau) - min(plateau):.2f}")
        print(f"\n  → 满分平台：{[round(d, 2) for d in plateau]}")
        print(f"  → 建议取平台中点：{mid:.2f}")
    else:
        print("\n  → 没有成片的满分平台，判据在这批语料上不稳")

    # 阈值两端的行为。
    #
    # ⚠️ 这里原来写的是"阈值极小时切得更碎"，**不成立** —— 原因是我的语料太干净：
    #    话题边界上的落差都在 ~1.0（正交向量），所以**任何**阈值都能切出真边界。
    #    那不是判据退化，是测试语料测不出退化。所以改成如实描述真实行为：
    #    · 阈值极小 → 不比真值多切几个（因为真边界落差本来就极大）
    #    · 阈值极大 → **靠判据 2（退出段内常态）仍然能切出边界**
    #      —— 这不是 bug，正是判据 2 存在的意义：落差不够大时，绝对值退出也算话题变了
    loose = evaluate(records, truth, embedder, 0.001)
    check("阈值极小时不会多切（真边界落差本来就极大，任何阈值都切得出）",
          len(loose["predicted"]) == len(truth),
          f"实际切出 {len(loose['predicted'])} 个断点，真值 {len(truth)} 个")
    strict = evaluate(records, truth, embedder, 0.99)
    # ⚠️ 这里原来只断言"至少切出 1 个"，**抓不住"漏边界"的 bug**：
    #    漏掉一个真边界仍然 ≥1，断言照样绿（门禁自检的 `delta_threshold_as_and`
    #    注入就是靠这个漏洞溜过去的）。
    #    改成**精确比对真边界集合** —— 漏一个就红。
    check("★ 阈值极大时靠判据 2（退出段内常态）仍能切出**全部**真边界",
          strict["predicted"] == truth,
          f"实际 {sorted(strict['predicted'])}，真值 {sorted(truth)} —— "
          f"漏掉任何一个都说明判据 1/2 的「或」被写成了「且」")
    check("阈值极大时不会切出假边界（准确率仍为 1）",
          strict["precision"] == 1.0, f"实际 {strict['precision']:.3f}")
    check("但阈值极大时切得不比阈值小时更多（单调性）",
          len(strict["predicted"]) <= len(loose["predicted"]),
          f"极大 {len(strict['predicted'])} vs 极小 {len(loose['predicted'])}")

    # ------------------------------------------------------------ 4. 另外两个判据
    section("4. 另外两个判据：时间间隔兜底、段长上限")

    # 同一话题，但中间隔了 8 小时 → 应该被切开
    same_topic = [
        {"id": "t1", "content": "微分方程直接解解不出来",
         "embedding": list(embedder.embed("微分方程直接解解不出来")),
         "timestamp": "2026-10-14T09:00:00+08:00"},
        {"id": "t2", "content": "微分方程换元变成标准方程",
         "embedding": list(embedder.embed("微分方程换元变成标准方程")),
         "timestamp": "2026-10-14T17:00:00+08:00"},   # 隔 8 小时
    ]
    gap_segments = segment_records([dict(r) for r in same_topic], embedder)
    check("★ 同一话题但隔了 8 小时 → 被时间兜底切开",
          len(gap_segments) == 2,
          f"实际 {len(gap_segments)} 段 —— '什么时候说的'本身是信息")

    # 时间戳缺失 → 不该因此被切（保守放行）
    no_ts = [dict(r) for r in records[:4]]
    for r in no_ts:
        r["timestamp"] = None
    no_ts_segments = segment_records(no_ts, embedder, break_delta=0.99)
    check("★ 时间戳缺失时不因时间而切段（保守放行）",
          len(no_ts_segments) == 1,
          f"实际 {len(no_ts_segments)} 段 —— 把'缺时间戳'当'隔了很久'会误切碎")

    # 段长上限
    DEFAULT_MAX = config_max_size()
    # ⚠️ 这里踩过两个假绿，都记下来：
    #
    # 假绿 1：原来断言 `all(s.size <= 3 ...)` —— 默认参数下每段本来就 ≤3
    #   （语料只有 18 条、话题块最多 4 条），所以关掉上限后断言照样为真。
    #
    # 假绿 2：改成"关掉上限 vs 开着上限对照"之后**仍然没抓住** ——
    #   因为"关掉上限"那一组我写的是**不传 max_segment_size**（从 config 读），
    #   而注入 `no_max_size` 正是把 config 改成 0 → 两组都变成"无上限" → 对照消失。
    #
    # 教训：**测参数时显式传参，不要依赖会被注入改掉的全局配置。**
    #   显式传 `max_segment_size=0` 才真的是"关掉上限"。
    without_cap = segment_records([dict(r) for r in records], embedder,
                                  break_delta=0.99, max_segment_size=0)
    longest_without = max(s.size for s in without_cap)
    capped = segment_records([dict(r) for r in records], embedder,
                             break_delta=0.99, max_segment_size=3)
    longest_with = max(s.size for s in capped)
    check("★ 关掉上限时段确实更长（证明上限真的在起作用）",
          longest_without > 3,
          f"关掉上限后最长段 {longest_without} 条 —— "
          f"如果它也 ≤3，说明上限根本没被测到")
    check("★ 开了上限后每段都不超过上限",
          all(s.size <= 3 for s in capped),
          f"实际各段大小 {[s.size for s in capped]}")
    check("上限确实把最长段压下来了",
          longest_with < longest_without,
          f"有上限 {longest_with} vs 无上限 {longest_without}")
    check("上限切完后条数不丢",
          sum(s.size for s in capped) == len(records))

    # 默认值也走一遍（确认 config 里的默认上限是个正数、且真被用上）
    default_capped = segment_records([dict(r) for r in records], embedder,
                                     break_delta=0.99, max_segment_size=DEFAULT_MAX)
    check("config 默认上限是正数",
          DEFAULT_MAX > 0, f"实际 {DEFAULT_MAX} —— 0 等于关掉上限")
    check("用默认上限时段不会超过它",
          all(s.size <= DEFAULT_MAX for s in default_capped),
          f"默认上限 {DEFAULT_MAX}，实际最长 {max(s.size for s in default_capped)}")

    # ------------------------------------------------------------ 5. 边界与健壮性
    section("5. 边界与健壮性")

    check("空输入返回空", segment_records([], embedder) == [])
    one = segment_records([{"id": "x", "content": "只有一条",
                            "embedding": list(embedder.embed("只有一条"))}], embedder)
    check("只有一条时是一段", len(one) == 1 and one[0].size == 1)
    check("缺向量的记录会被现算（不跳过 —— 跳过会让段边界错位）",
          len(segment_records([{"id": "y", "content": "没有向量"}], embedder)) == 1)

    # 标定工具能跑
    from memory.segmenter import segmentation_calibration

    report = segmentation_calibration(records, embedder)
    check("标定工具能输出报告", "落差分布" in report and "相邻相似度" in report)
    check("标定报告会给出会切出几个断点", "会切出" in report)

    # ------------------------------------------------------------ 6. 说明书：这个测试没证明什么
    section("6. ⚠️ 这个测试证明什么、没证明什么")

    print("""
  证明了：
    · 落差判据在**结构清晰**的话题切换上有效（满分平台存在且足够宽）
    · 时间兜底与段长上限各自独立生效
    · 缺时间戳时保守放行（不误切）

  **没有证明**：
    · 真实语料上的最优阈值。真实对话的话题切换比这批语料模糊得多，
      而且本机小模型的余弦分数被压得很扁（任何两句都 0.3–0.5）。
    · **这批语料是"人造语义"（同话题向量一致、异话题正交）**，
      所以它的边界落差接近 1.0，**比真实语料干净得多**。
      真实语料上会不会有这么多满分阈值，现在不知道。
    · 所以 `SEGMENT_BREAK_DELTA` 的默认值**必须在真实语料上再标定一次**
      （用 `segmentation_calibration()` 把真实分布摊开看）。
    · 标定之前，这个阈值是**起点**，不是定论。
""")

    # ------------------------------------------------------------ 汇总
    print(f"\n{'=' * 46}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("\n失败明细：")
        for item in _failures:
            print(f"  - {item}")
    print(f"{RESULT_MARKER} passed={_passed} failed={_failed}")
    return 1 if _failed else 0


def config_default() -> float:
    import config

    return float(config.SEGMENT_BREAK_DELTA)


def config_max_size() -> int:
    import config

    return int(config.SEGMENT_MAX_SIZE)


if __name__ == "__main__":
    sys.exit(main())
