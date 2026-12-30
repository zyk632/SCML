"""工作集的 CLOCK（二次机会）+ 三个区：主集 / 堆 / 候补区（2026-10-26）。

## 为什么不是"按最近使用取前 8 条"

那是 LRU 截断：**只要插进一条新线，第 9 条立刻被挤出去**，哪怕你 5 分钟前才提过它。
用户 2026-10-26 提的 CLOCK 思路正是治这个：给每条线一个"温度"，要腾位置时
从指针处扫一圈，**遇到还热的就放过（第二次机会，但降一级），遇到冷的才收回**。

## 三个区（用户 2026-10-18 的"冗余"设计 + 2026-10-26 的"候补区"）

```
主集 8 条 ──被挤出──▶ 候补区 3 条 ──再被挤出──▶ 遣送（status=dormant）
   ▲                        │
   └────── 又提到它 ─────────┘（就地复活，不用重建成新线）
```

| 区 | 怎么进来 | 怎么出去 | 参与"顺带展开"吗 |
|---|---|---|---|
| `main` 主集 | 证据够的新话题；堆里被再提到 | 被 CLOCK 挤出 → `victim` | ✅ |
| `heap` 堆 | 证据不足的新话题（没实体、也没明确说换话题） | 再被提到 → 转正 `main`；一直没人提 → 过期 | ❌ |
| `victim` 候补区 | 从主集被挤出 | 再被提到 → 复活 `main`；候补满 → 遣送 | ❌ |

⚠️ **候补区和堆都不进 prompt**（不参与顺带展开），所以"总容量 8+2+3"不会撑上下文。
它们只影响"这条消息归到哪条线"和"能不能秒回"。

## 温度（`ref_bits`，0~3）

| 值 | 含义 |
|---|---|
| 3 | 刚提过（满格） |
| 2 | 在退 |
| 1 | 边缘，再被扫一下就 0 |
| 0 | 冷，扫描到就收回 |

**两个降温点**（少一个都不行）：
1. **换入新线时全体 −1** —— "你开了新话题"本身就是时间流逝（用户 2026-10-26 的原话：
   *"被换进工作集也要降一级吧，不然都是满的，你后面怎么知道换哪个"*）；
2. **扫描经过时 −1** —— 这是 CLOCK 的本体：第二次机会是拿一次降温换的。
   只跳过不降温的话，全满时指针会**一直转圈**，永远收不掉任何一条线。

## 什么时候用"冗余"（key 问题）

**只在"要建新线、但证据不够进主集"时用**：

- 表头抽到了实体（`title_source == 'entity'`）→ 证据够 → 主集；
- 或者这句话带转折词（"对了/另外"，路由信号 `transition`）→ 意图够 → 主集；
- 两者都没有 → **不确定** → 进堆观察。
- 堆也满了（`THREAD_HEAP_SIZE`）→ **不建线**（只落库、并到当前主线）：
  连 2 个候补位都排不上，说明证据强度连"临时话题"都不够。

## 一个已知的坑

堆里的线用的是"截断表头"，而截断表头**不参与标题匹配**（实测让澄清率飙到 21%），
所以它可能认不回来、永远转不了正。缓解：`is_review_query` 这类兜底 + 用户再次
明确提到时按实体归回。这里不做额外机制，先把"温度"跑起来，用日志观察命中率。
"""

from __future__ import annotations

from typing import Any

import config

ZONE_MAIN = "main"
ZONE_HEAP = "heap"
ZONE_VICTIM = "victim"
ZONE_NONE = "none"

MAX_BITS = 3
_STATUS_ACTIVE = "active"
_STATUS_DORMANT = "dormant"

# 一次扫描最多绕几圈：值域 0~3，绕 4 圈后所有线都必然跌到 0。
_MAX_LAPS = 4


def enabled() -> bool:
    return bool(getattr(config, "THREAD_CLOCK_ENABLED", True))


def choose_zone(
    store: Any, chat_id: str, *, title_source: str, signal: str
) -> str | None:
    """新线该进哪个区；返回 `None` 表示"别建线"。"""
    if not enabled():
        return ZONE_MAIN
    strong = str(title_source) == "entity" or str(signal) == "transition"
    if strong:
        return ZONE_MAIN
    heap = store.threads_in_zone(chat_id, ZONE_HEAP)
    if len(heap) >= int(getattr(config, "THREAD_HEAP_SIZE", 2)):
        return None
    return ZONE_HEAP


def touch(store: Any, thread_id: str) -> dict[str, Any]:
    """用户提到某条线：温度拉满；如果它原来在堆/候补区，就转正/复活。"""
    if not enabled():
        return {}
    thread = store.get_thread(thread_id)
    if thread is None:
        return {}
    zone = str(thread.get("zone") or ZONE_MAIN)
    revived = zone in (ZONE_HEAP, ZONE_VICTIM)
    store.set_thread_lifecycle(
        thread_id, ref_bits=MAX_BITS, zone=ZONE_MAIN, status=_STATUS_ACTIVE
    )
    report: dict[str, Any] = {"promoted": revived, "from": zone if revived else ""}
    if revived:
        report.update(make_room(store, str(thread["chat_id"])))
    return report


def on_new_thread(store: Any, chat_id: str, thread_id: str) -> dict[str, Any]:
    """换入一条新线之后调用：老线全体降温，再按需要腾位置。"""
    if not enabled():
        return {"decayed": 0, "moved": [], "retired": []}
    decayed = store.decay_ref_bits(chat_id, exclude_thread_id=thread_id)
    report: dict[str, Any] = {"decayed": int(decayed)}
    report.update(make_room(store, chat_id))
    return report


def make_room(store: Any, chat_id: str) -> dict[str, Any]:
    """主集超过容量时用 CLOCK 收线：先进候补区，候补区满了才真正遣送。"""
    moved: list[str] = []
    retired: list[str] = []
    if not enabled():
        return {"moved": moved, "retired": retired}
    cap = int(getattr(config, "THREAD_WORKING_SET", 8))
    victim_cap = int(getattr(config, "THREAD_VICTIM_SIZE", 3))
    guard = 0
    while True:
        main = store.threads_in_zone(chat_id, ZONE_MAIN)
        if len(main) <= cap:
            break
        guard += 1
        if guard > 64:      # 防御：配置被改成 0 或数据异常时不要死循环
            break
        victim = _scan_one(store, chat_id, main)
        if victim is None:
            break
        store.set_thread_lifecycle(victim, zone=ZONE_VICTIM, ref_bits=0)
        moved.append(victim)
        victims = store.threads_in_zone(chat_id, ZONE_VICTIM)
        while len(victims) > victim_cap:
            oldest = victims[0]
            store.set_thread_lifecycle(
                str(oldest["thread_id"]), zone=ZONE_NONE,
                status=_STATUS_DORMANT, ref_bits=0,
            )
            retired.append(str(oldest["thread_id"]))
            victims = victims[1:]
    return {"moved": moved, "retired": retired}


def _scan_one(store: Any, chat_id: str, main: list[dict]) -> str | None:
    """从指针处环形扫一圈，按 CLOCK 规则挑一条收回。

    **扫过必降温**：这是"第二次机会"的代价，也是算法能终止的原因
    （只跳过不降温的话，全满时指针会永远转下去）。
    """
    ordered = sorted(main, key=lambda t: int(t.get("seq") or 0))
    if not ordered:
        return None
    pos = int(store.clock_pos(chat_id))
    ring = [t for t in ordered if int(t.get("seq") or 0) > pos]
    ring += [t for t in ordered if int(t.get("seq") or 0) <= pos]
    for _lap in range(_MAX_LAPS):
        for entry in ring:
            thread_id = str(entry["thread_id"])
            fresh = store.get_thread(thread_id)
            if fresh is None or str(fresh.get("zone")) != ZONE_MAIN:
                continue
            bits = int(fresh.get("ref_bits") or 0)
            if bits > 0:
                store.set_thread_lifecycle(thread_id, ref_bits=bits - 1)
                continue
            store.set_clock_pos(chat_id, int(fresh.get("seq") or 0))
            return thread_id
    return None
