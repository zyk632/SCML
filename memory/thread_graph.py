"""按话题线做**图展开**：从当前主线出发，按拓扑步数取"附近的事件点"。

## 距离定义（用户 2026-10-17 口述，见 `决策记录.md` 第 42.3）

用户原话：

> 规定的话：**以主线最新事件点与其他支线的最新事件点的距离为一个步长**；
> **如果是和主线最新事件点的上一个事件点，那就为二个步长**。

翻成规则：

```
position = 这条消息在它自己线里的位置（0 = 最新）

d = 0   当前主线 position=0
d = 1   支线     position=0        ← "其他支线的最新事件点 = 1 步"
d = n+1 任何线   position=n        ← "主线上一事件 = 2 步"（n=1 时 d=2）
```

**为什么不是"同线往回 1 条 = 1 步"**：
那样主线自己会占满最近的半径，**支线永远在半径外** ——
用户同时提的另一件事永远进不来。用户这条规定是刻意的。

## ⚠️ 同距离怎么排（第 42.7 的"硬骨头"，这里定了）

`d=1` 里会同时有多条支线（用户同时有 3 条活跃线时就 3 个点）。
**排序规则**：

1. 距离小的先
2. 同距离时，**当前主线优先**（`d=0` 只有一个，但防御性地留着）
3. 再按**线的 `updated_at` 倒序**（最近说过的更靠前）
4. 再按 position 正序（同一条线里，新的在前）

**⚠️ 这是全流程唯一用时间的地方，而且只用于"同距离排序"，不用于衰减。**
衰减（半径外降权）完全由**拓扑步数**决定，
所以没有违背 GPT 对"时间半衰期"的否决（第 37.2）。

## 这个模块**只做召回，不做打分**

返回的是"该不该进候选"，不是"排第几"。
和向量检索的分数怎么融合，是**另一个决定**（第 46.6 待做第 3 条）——
本模块刻意不掺和，免得两个衰减因子叠在一起没人能解释。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class GraphHit:
    """一个被图展开取到的事件点。"""

    distance: int
    thread_id: str
    thread_title: str
    is_active: bool        # 是否是**锚点线**（默认 = 当前主线）
    position: int
    message: dict[str, Any]
    why: str

    @property
    def content(self) -> str:
        return str(self.message.get("text_raw") or "")

    def __str__(self) -> str:
        flag = "★" if self.is_active else " "
        return f"d={self.distance}{flag} {self.thread_title[:12]:<12} {self.content[:26]}"


def _distance(position: int, is_active: bool) -> int:
    """位置 → 拓扑步数（第 42.3）。`is_active` 这里指"是否是锚点线"。"""
    if position == 0:
        return 0 if is_active else 1
    return position + 1


def _why(position: int, is_active: bool) -> str:
    where = "锚点线" if is_active else "其他线"
    return f"{where}最新点" if position == 0 else f"{where}往前 {position} 条"


def expand_by_graph(
    store: Any,
    chat_id: str,
    *,
    max_radius: int = 2,
    per_thread: int = 4,
    limit: int = 20,
    max_threads: int | None = None,
    anchor_thread_id: str | None = None,
) -> list[GraphHit]:
    """从**锚点线**出发，按拓扑步数取附近的事件点。

    参数：
        store             `MessageStore`
        max_radius        最大步数（含）
        per_thread        每条线最多取几条
        limit             总条数上限
        max_threads       ★ 工作集大小（LRU，用户 2026-10-18 的设计）
        anchor_thread_id  ★★ **从哪条线展开**（默认 = 当前主线）

    ## ★★ `anchor_thread_id` 是关键（实测逼出来的）

    第一版**永远从当前主线展开**，长链实验（`experiments/graph_longchain.py`）证明这样很糟：

    | 查询 | 定向展开（从判定的线） | 无条件展开（从当前主线） |
    |---|---|---|
    | "某公司那个申请到哪一步了" | **10/10 覆盖整条链** | 2/10 + **4 条噪音** |
    | "数学好难"（不该带某公司） | 不展开 → 0 条某公司 | **硬带 2 条某公司** |

    **"无条件展开"错在假设"当前主线就是用户问的"** —— 用户可能问的是别的线。

    **正确用法**（第 42 节图设计的本意）：
    > 跨会话检索负责**找到门**；关系图负责**进门后恢复房间之间的联系**。

    "找到门"= 先判断查询属于哪条线（`thread_router`）；
    "进门后"= 用那条线当锚点展开。**判不到门就不要进门。**

    **永不抛异常**：任何查询失败都返回已取到的部分（空列表）。
    """
    try:
        threads = store.list_threads(chat_id)
    except Exception:  # noqa: BLE001
        return []
    if not threads:
        return []

    # ★ 只展开**主集**里的线（2026-10-26）：
    #   堆（证据不足的新线）和候补区（刚被挤出、等着复活的老线）都**不进 prompt** ——
    #   它们只负责"归线/秒回"，不负责"顺带看见"。这样总容量 8+2+3 也不会撑上下文。
    try:
        from memory.thread_clock import ZONE_MAIN as _ZONE_MAIN, enabled as _clock_on

        if _clock_on():
            main_only = [
                t for t in threads
                if str(t.get("zone") or _ZONE_MAIN) == _ZONE_MAIN
            ]
            # 防御：主集空（配置成 0 或迁移还没跑）→ 退回全量，宁可多带别空白
            if main_only:
                threads = main_only
    except Exception:  # noqa: BLE001 —— 分区读不出来时按老行为
        pass

    # ★ LRU 工作集：`list_threads` 已按 `updated_at DESC` 排好，
    #   前 N 条就是"最近用过的 N 条"。换入换出不需要额外字段。
    if max_threads is not None and max_threads > 0:
        threads = threads[:max_threads]

    try:
        active_id = store.active_thread(chat_id)
    except Exception:  # noqa: BLE001
        active_id = None

    # 锚点：优先用调用方给的（"查询判定出的那条线"），否则退回当前主线
    anchor_id = anchor_thread_id or active_id

    # `list_threads` 已按 `updated_at DESC` 返回 → 下标就是"最近说过"的次序
    recency_rank = {t["thread_id"]: index for index, t in enumerate(threads)}

    hits: list[GraphHit] = []
    for thread in threads:
        thread_id = str(thread["thread_id"])
        is_active = (thread_id == anchor_id)
        try:
            recent = store.messages_of_thread(
                thread_id, limit=per_thread, newest_first=True
            )
        except Exception:  # noqa: BLE001
            continue
        for position, message in enumerate(recent):
            distance = _distance(position, is_active)
            if distance > max_radius:
                continue
            hits.append(
                GraphHit(
                    distance=distance,
                    thread_id=thread_id,
                    thread_title=str(thread.get("title") or ""),
                    is_active=is_active,
                    position=position,
                    message=message,
                    why=_why(position, is_active),
                )
            )

    hits.sort(
        key=lambda hit: (
            hit.distance,
            0 if hit.is_active else 1,
            recency_rank.get(hit.thread_id, 10**6),
            hit.position,
        )
    )
    return hits[:limit]


def render_graph(hits: list[GraphHit], *, width: int = 40) -> str:
    """把展开结果排成一张能直接看的表（排查用）。"""
    if not hits:
        return "（没有可展开的话题线）"
    lines = [f"{'步':>3}  {'主线':<4}{'线':<14}{'位置':>4}  内容"]
    lines.append("-" * 74)
    for hit in hits:
        content = hit.content.replace("\n", " ")
        if len(content) > width:
            content = content[: width - 1] + "…"
        lines.append(
            f"{hit.distance:>3}  {'★' if hit.is_active else ' ': <4}"
            f"{hit.thread_title[:12]:<14}{hit.position:>4}  {content}"
        )
    return "\n".join(lines)
