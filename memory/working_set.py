"""工作集：**不按时间、按步长**取"最近在聊的几条线"。

## 为什么这里没有"按时间的半衰期"

被否决过，别再加回来（`决策记录.md` 第 37.2 节，GPT 的 K 项）：

> **否决加时间半衰期** —— 会话上下文的相关性主要由**话题状态**决定，
> 不由墙钟时间决定。用户十分钟前提但**尚未解决**的问题，
> 可能比一分钟前的寒暄重要。

用户说的"半衰期"其实指的是**逻辑顺序**（谁在谁后面说的），不是真实时刻。
所以衰减的单位是**步（拓扑距离）**，不是小时。

## 步长定义（`决策记录.md` 第 42.3，用户口述）

```
position = 这条消息在它自己那条线里的位置（0 = 最新）

d = 0   锚点线（默认当前主线）的最新点
d = 1   其他线的最新点            ← "其他支线的最新事件点 = 1 步"
d = n+1 任意线往前第 n 条          ← "主线上一事件 = 2 步"
```

**为什么不是"同线往回 1 条 = 1 步"**：那样主线自己会占满最近的半径，
用户同时提的另一件事永远进不来 —— 那条规定是刻意的。

时间只在**同距离排序**时用（第 42.7：最近说过的排前面），**不参与衰减**。

## 工作集管"哪些线在圈内"，步长管"圈内怎么取点"

- 工作集：按**最近使用**取前 `THREAD_WORKING_SET` 条（+`SLACK` 条冗余，
  用户说的"临时多 1~2 个"）。这是"选线"，不是"衰减"。
- 步长：圈内按 `d` 取值，半径外不要。

## 它回答的是哪一类问题

"我这几天是不是有点乱""我最近在忙什么"这种**没有实体、在回顾全局**的话。
这类话判不到具体某条线，但恰恰最需要"把最近几条线摊开看一眼"。
（有实体的话走定向那条路：直接按线取整条链，不需要图。）
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import config
from memory.entity_extractor import entity_names
from memory.thread_graph import GraphHit, expand_by_graph

# 回顾/自评的词。**宁可少认**：认错了会把"随便一句感慨"变成"翻旧账"。
REVIEW_HINTS: tuple[str, ...] = (
    "这几天", "这两天", "这阵子", "这一阵", "最近",
    "我是不是", "在忙什么", "忙些什么", "忙啥",
    "有点乱", "什么情况", "总体来说", "加起来",
)


def is_review_query(text: str, *, known: Iterable[str] = ()) -> bool:
    """这句话是不是"在回顾全局"（没有实体、在问最近怎么样）。

    两条同时成立才算：

    1. 有回顾词（"最近/这几天/我是不是/在忙什么"…）；
    2. **没有抽到任何实体** —— 抽到了就说明它在说某件具体的事，
       该走定向那条路（按线取整条链），不该摊开整个工作集。

    举例（实测过的）：
        "我这几天是不是有点乱"   → True    （回顾词有、实体无）
        "我最近在忙什么"         → True
        "某公司那边有信儿了吗"     → False   （有实体「某公司」，定向）
        "数学好难"               → False   （没有回顾词）
    """
    norm = (text or "").strip()
    if not norm:
        return False
    if not any(hint in norm for hint in REVIEW_HINTS):
        return False
    return not entity_names(norm, known=known)


def build_working_set(
    store: Any,
    chat_id: str,
    *,
    radius: int | None = None,
    per_thread: int = 3,
    limit: int | None = None,
) -> list[GraphHit]:
    """取"工作集内、半径内"的事件点。**不按时间过滤**（见模块说明）。

    `max_threads` 用配置里的工作集大小 + 冗余；`radius` 用配置里的步长半径。
    任何异常都返回空列表（这是补充材料，不能拖垮回答）。
    """
    if store is None or not chat_id:
        return []
    try:
        max_threads = int(config.THREAD_WORKING_SET) + int(
            config.THREAD_WORKING_SET_SLACK
        )
    except Exception:  # noqa: BLE001
        max_threads = 8
    return expand_by_graph(
        store,
        chat_id,
        max_radius=int(config.THREAD_GRAPH_RADIUS if radius is None else radius),
        per_thread=int(per_thread),
        limit=int(config.THREAD_GRAPH_LIMIT if limit is None else limit),
        max_threads=max_threads,
    )


def render_working_set(hits: list[GraphHit], *, width: int = 60) -> str:
    """把工作集渲染成一小段文字（给 prompt 用）。

    按步长分组，**每组只说一条线的最近点**不会单独出现两次 —— 同一对
    (线, 内容) 去重，避免"同一条消息既是 0 步又是 1 步"那种重复。
    """
    if not hits:
        return ""
    seen: set[tuple[str, str]] = set()
    lines: list[str] = []
    for hit in hits:
        content = " ".join(hit.content.split())
        if not content:
            continue
        key = (hit.thread_id, content)
        if key in seen:
            continue
        seen.add(key)
        title = hit.thread_title or "（未命名）"
        when = "最近一条" if hit.position == 0 else f"往前第 {hit.position} 条"
        if len(content) > width:
            content = content[: width - 1] + "…"
        lines.append(f"- [{hit.distance} 步] 「{title}」{when}：{content}")
        if len(lines) >= 12:
            break
    return "\n".join(lines)
