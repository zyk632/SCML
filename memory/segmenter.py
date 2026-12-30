"""话题分段：把一段连续的消息切成"话题段"。

规格来源：ARCHITECTURE 附录 K.2（相邻句余弦差判据）
用途：巩固的聚类输入、对话内压缩的分段、窗口内提取的单位

## 为什么按"相邻相似度落差"而不是别的方式

| 做法 | 问题 |
|---|---|
| 按固定条数切（每 10 条一段） | **会把一个话题劈成两半**，或把两个话题粘在一起 —— 切点跟语义无关 |
| 按时间来切（每 30 分钟一段） | 用户可能在一个话题里聊两小时，也可能一分钟换三个话题 |
| **按相邻相似度落差** | ✅ 切点落在**语义真的变了**的地方；规格 §K.2 选的就是它 |

## ⚠️ 阈值现在是"待定"状态，这不是偷懒

`SEGMENT_BREAK_DELTA` 的取值**取决于真实语料**，而本机实测过：
本地小模型的余弦分数**被压得很扁**（任何两句中文都在 0.3–0.5，
阈值 0.6 一个都切不掉 —— 见 `检索索引实测.md`）。

**这意味着"绝对相似度低于某值就断"这个判据在小模型上基本失效**
（因为所有相邻对的相似度都低）。所以这里用的是**落差（delta）**：

    断点 = 相邻相似度**比前一个相邻相似度明显下降**（掉幅超过 SEGMENT_BREAK_DELTA）

用**相对**落差而不是**绝对**阈值，正是为了绕开"分数被压扁"这个问题 ——
分数整体偏低无所谓，**只要话题切换处的落差相对更大**就能被切出来。

**但具体掉多少算"明显"，必须用真实语料标定。** 现在的默认值是个起点，
`segmentation_calibration()` 就是为标定准备的（它会打印每对相邻的相似度与落差，
让你看到真实分布再做决定）。**在标定之前，不要把这个阈值当定论。**
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

import config

# 分段结果里每条记录会带上这个键，标明它属于第几段（从 0 开始）
SEGMENT_FIELD = "segment_index"


@dataclass(slots=True)
class Segment:
    """一个话题段。"""

    index: int
    records: list[dict] = field(default_factory=list)
    # 段内相邻相似度的均值（段越"紧凑"这个值越高）
    cohesion: float = 0.0
    # 与上一段之间的落差（越大说明切得越干净）
    break_delta: float = 0.0
    # 切在这一对之间的原因（排查"为什么这里断了"要看）
    reason: str = ""

    @property
    def size(self) -> int:
        return len(self.records)

    @property
    def first_timestamp(self) -> str | None:
        return self.records[0].get("timestamp") if self.records else None

    @property
    def last_timestamp(self) -> str | None:
        return self.records[-1].get("timestamp") if self.records else None

    def ids(self) -> list[str]:
        return [str(r.get("id")) for r in self.records if r.get("id")]

    def texts(self) -> list[str]:
        return [str(r.get("content") or "") for r in self.records]

    def summary(self) -> str:
        return (
            f"段 {self.index}: {self.size} 条"
            f"｜凝聚度 {self.cohesion:.3f}"
            f"｜与上段落差 {self.break_delta:.3f}"
            + (f"｜{self.reason}" if self.reason else "")
        )


def _embed_all(records: list[dict], embedder) -> list[list[float]]:
    """取每条记录的向量；缺向量的**就现算一个**（不跳过 —— 跳过会造成段边界错位）。"""
    vectors: list[list[float]] = []
    for record in records:
        vector = record.get("embedding")
        if not vector:
            vector = embedder.embed(str(record.get("content") or ""))
        vectors.append(list(vector))
    return vectors


def _adjacent_sims(vectors: list[list[float]]) -> list[float]:
    from embedding import cosine_similarity

    return [
        cosine_similarity(vectors[i], vectors[i + 1])
        for i in range(len(vectors) - 1)
    ]


def segment_records(
    records: Iterable[dict],
    embedder=None,
    *,
    break_delta: float | None = None,
    max_segment_size: int | None = None,
) -> list[Segment]:
    """把连续记录切成话题段。**顺序敏感**（传进来的顺序就是时间顺序）。

    参数：
        records          记录序列（按时间升序）
        break_delta      落差阈值：相邻相似度比前一对掉这么多就算断点。
                         None → 取 `config.SEGMENT_BREAK_DELTA`
        max_segment_size 单段最大条数。超过就**强制切**（防止一个话题聊太久导致
                         摘要卡塞不下）。None → 取 `config.SEGMENT_MAX_SIZE`

    返回 `list[Segment]`，每条记录里会写入 `segment_index`。

    ## 判据的细节（两处，都有理由）

    **① 用"落差"而不是"绝对阈值"**
        小模型的余弦被压得很扁（任何两句都 0.3–0.5），绝对阈值切不出东西。
        落差是相对的 —— 分数整体偏低不影响判断。

    **② 落差明显 "或" 掉到段内均值以下 —— 是"或"，不是"且"**
        ⚠️ 第一版把这两个条件写成了**"且"**（`drop >= delta and sim_now < baseline`），
        结果是**阈值调大时反而漏掉真边界**：实测语料里有一个落差 0.986 的边界，
        阈值 0.99 时 `drop >= delta` 不成立 → 整个条件不成立 → **边界被漏掉**。
        仔细想，两个条件本意是**互相补充**的两种"话题变了"的证据：
            · 落差大 → 相对前一对明显掉了（不管绝对值多少）
            · 低于段内均值 → 绝对值上退出了本段的"常态"（落差不大但退出明显）
        任一成立就该断。这个 bug 是**阈值扫描**暴露的，不是靠读代码看出来的。

    **③ 段落刚开头（不足 2 个对比）时不看基线**
        段落开头没有"常态"可言。第一版会用**唯一一个**相似度当基线，
        而 `sim_now < sim_prev` 只要略降成立 —— **过于宽松，容易误切**。
        所以要求至少 2 个对比才启用基线判据。
    """
    from embedding import cosine_similarity  # noqa: F401  保持依赖显式

    items = list(records)
    if not items:
        return []

    delta_threshold = (
        config.SEGMENT_BREAK_DELTA if break_delta is None else float(break_delta)
    )
    max_size = (
        config.SEGMENT_MAX_SIZE if max_segment_size is None else int(max_segment_size)
    )
    if embedder is None:
        from embedding import get_embedder

        embedder = get_embedder()

    vectors = _embed_all(items, embedder)
    sims = _adjacent_sims(vectors)

    segments: list[Segment] = []
    current: list[dict] = [items[0]]
    current_sims: list[float] = []

    for i in range(1, len(items)):
        sim_prev = sims[i - 2] if i >= 2 else None
        sim_now = sims[i - 1]
        reason = ""

        # 判据 1 或 2：语义落差
        if sim_prev is not None:
            drop = sim_prev - sim_now
            if drop >= delta_threshold:
                reason = f"语义落差 {drop:.3f} ≥ {delta_threshold}"
            elif len(current_sims) >= 2:
                # 段落已有"常态"可比：退出常态也算断
                baseline = sum(current_sims) / len(current_sims)
                if sim_now < baseline:
                    reason = f"相似度 {sim_now:.3f} 退出段内常态 {baseline:.3f}"

        # 判据 3：时间隔太久
        if not reason:
            gap = _gap_minutes(items[i - 1].get("timestamp"), items[i].get("timestamp"))
            if gap is not None and gap >= config.SEGMENT_IDLE_GAP_MINUTES:
                reason = f"时间间隔 {gap:.0f} 分钟（阈值 {config.SEGMENT_IDLE_GAP_MINUTES}）"

        # 判据 4：段太长，强制切
        if not reason and max_size > 0 and len(current) >= max_size:
            reason = f"段已达上限 {max_size} 条"

        if reason:
            segments.append(_close_segment(len(segments), current, current_sims,
                                           sim_now, reason))
            current = [items[i]]
            current_sims = []
        else:
            current.append(items[i])
            current_sims.append(sim_now)

    segments.append(_close_segment(len(segments), current, current_sims, 0.0, "末尾"))

    # 把段号写回记录（就地改 —— 调用方拿到的就是带段号的同一批记录）
    for segment in segments:
        for record in segment.records:
            record[SEGMENT_FIELD] = segment.index

    return segments


def _close_segment(index: int, records: list[dict], sims: list[float],
                   break_delta: float, reason: str) -> Segment:
    cohesion = sum(sims) / len(sims) if sims else 1.0
    return Segment(
        index=index,
        records=list(records),
        cohesion=cohesion,
        break_delta=break_delta,
        reason=reason,
    )


def _gap_minutes(before: str | None, after: str | None) -> float | None:
    """两条记录之间隔了多少分钟。**解析不出来就返回 None（不判、不断段）**。

    与项目里另一条约定一致：**信息缺失时保守放行**（缺时间戳不能当成"隔了很久"，
    否则会把一段连续对话误切成很多段 —— 假切比不切更糟）。
    """
    from memory.retrieval import _parse_timestamp

    first = _parse_timestamp(before)
    second = _parse_timestamp(after)
    if first is None or second is None:
        return None
    delta = (second - first).total_seconds() / 60.0
    return delta if delta >= 0 else None


def segmentation_calibration(records: Iterable[dict], embedder=None) -> str:
    """**标定用**：打印每对相邻记录的相似度与落差，供你定 `SEGMENT_BREAK_DELTA`。

    为什么需要它：阈值取决于真实语料，而小模型的分数被压得很扁。
    **与其猜一个值，不如把真实分布摊开来看。**

    怎么用：
        python -c "from memory.segmenter import *; ..."   # 或看 verify 里的调用
    读法：
        · 如果落差分布很平（都是 0.0x）→ 落差判据在这批语料上**分不出来**
          → 该换判据（比如用时间间隔，或引入 LLM 判定）
        · 如果某些位置落差明显突出（0.2+）→ 那些就是真话题边界，阈值取中间偏下
    """
    items = list(records)
    if len(items) < 2:
        return "记录太少（需要至少 2 条）"
    if embedder is None:
        from embedding import get_embedder

        embedder = get_embedder()

    vectors = _embed_all(items, embedder)
    sims = _adjacent_sims(vectors)

    lines = ["相邻相似度与落差（用于标定 SEGMENT_BREAK_DELTA）：",
             f"{'#':>4}  {'相似度':>8}  {'落差':>8}  内容"]
    drops: list[float] = []
    for i, sim in enumerate(sims):
        drop = (sims[i - 1] - sim) if i >= 1 else 0.0
        drops.append(drop)
        left = str(items[i].get("content") or "")[:16]
        right = str(items[i + 1].get("content") or "")[:16]
        lines.append(f"{i:>4}  {sim:>8.3f}  {drop:>8.3f}  {left} → {right}")

    if drops:
        drops_sorted = sorted(drops)
        lines.append("")
        lines.append(f"落差分布：最小 {drops_sorted[0]:.3f}｜"
                     f"中位 {drops_sorted[len(drops_sorted) // 2]:.3f}｜"
                     f"最大 {drops_sorted[-1]:.3f}")
        lines.append(f"当前阈值 SEGMENT_BREAK_DELTA = {config.SEGMENT_BREAK_DELTA}")
        over = sum(1 for d in drops if d >= config.SEGMENT_BREAK_DELTA)
        lines.append(f"按当前阈值会切出 {over} 个断点"
                     f"（占 {over / len(drops) * 100:.0f}%）")
        if over == 0:
            lines.append("⚠️ 一个断点都切不出来 —— 阈值太高，或落差判据在这批语料上失效了")
        elif over / len(drops) > 0.5:
            lines.append("⚠️ 断点超过一半 —— 阈值太低，会把连续对话切碎")
    return "\n".join(lines)
