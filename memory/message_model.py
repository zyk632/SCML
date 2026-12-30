"""消息模型 + 话题线的**门面**：给宿主层用。

## 为什么需要这一层

`im_adapter.py` 有一条硬约束（`verify_interfaces.py` 在查）：

> **宿主不该知道存储实现** —— `im_adapter` 不 import `store`。

而我第一版接线时直接写了 `from store.message_store import MessageStore`，
**当场被门禁抓到**。所以把"建 store"和"抽实体+判归属+落库"这套动作
收进 `memory/` 里，宿主只调这里的函数。

## 分层

```
im_adapter（宿主）  →  memory.message_model（本模块）  →  store.message_store
                   →  memory.thread_router
                   →  memory.entity_extractor
```

`memory/` 依赖 `store/` 是**正常方向**（下层被上层依赖）；
`im_adapter` 依赖 `memory/` 也是正常方向。
**反向（`im_adapter` → `store`）被门禁禁止** —— 它会让"换存储实现"牵扯到宿主。
"""

from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any, Callable

import config
from memory.entity_extractor import entity_names
from memory.routing import route_query
from memory.thread_router import (
    ACTION_NEW, ACTION_REUSE, CONTINUITY_GAP_S as _CONTINUITY_GAP_S,
    SIGNAL_COHESION, SIGNAL_DEFAULT, Thread, route,
)
from memory.thread_title import detect_state, make_header_with_source
from store.message_store import MessageStore, _parse

# 判断结果的几种结局（给调用方做分支/日志用）
OUTCOME_REUSE = "reuse"        # 归到已有线
OUTCOME_NEW = "new"            # 新开一条线
OUTCOME_CLARIFY = "clarify"    # 判不出来，thread_id 为 None
OUTCOME_SKIPPED = "skipped"    # 没启用（store 是 None）
OUTCOME_SMALLTALK = "smalltalk"  # 寒暄/应答：不建线（2026-10-23）
OUTCOME_REVIEW = "review"      # 回顾型（"我最近在忙什么"）：不建线（2026-10-25）
OUTCOME_NO_ROOM = "no_room"    # 主集与堆都满：不建线，只落库（2026-10-26）


def _is_smalltalk(text: str) -> bool:
    """寒暄/应答/无线索短句不建线。

    用户原话（2026-10-23）：
    > 寒暄这种貌似没有单开一条线的必要，因为没有什么值得回忆的点。

    只跳过"招呼/应答"和"无线索短句"；
    "帮我写个排序"这类自足技术问题仍然建线（它可能是真话题）。
    """
    try:
        result = route_query(text)
    except Exception:  # noqa: BLE001 —— 路由坏了不能影响旁路
        return False
    if result.needs_memory:
        return False
    reason = result.reason or ""
    return reason.startswith("招呼") or reason == "无线索短句"


# 紧跟前一条的追问：应该沿用上一条线，不能因为实体匹配跑回旧话题。
_FOLLOWUP = re.compile(
    r"^(这|那)\s*\d+\s*张|^(这|那)(几|些)?张|刚才|上面|前面|你呀|"
    r"重新(说|看)|说下你的看法|第\s*\d+\s*张"
)



def build_message_store(db_path: str | None = None) -> MessageStore:
    """建一个 MessageStore（宿主不该自己 new，只该调这个）。"""
    return MessageStore(db_path)


def track_message(
    store: MessageStore | None,
    chat_id: str,
    text: str,
    platform_message_id: str | None = None,
    *,
    has_attachments: bool = False,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """抽实体 → 判归属 → 落库。返回判断结果，**永不抛异常**。

    ## 三种结局

    | 结局 | 做什么 |
    |---|---|
    | `reuse` | 归到那条线，把新抽到的实体**累积**进去 |
    | `new` | 建一条新线，并**设为当前主线**（= git checkout） |
    | `clarify` | `thread_id=None` 先存着 —— **不阻塞落库**，等用户澄清后回填 |

    ## 为什么吞所有异常

    这是**旁路**：它出错不能影响用户收到回复。
    但"吞"不等于"静默"—— 一定要通过 `log` 留痕。
    """
    if store is None:
        return {"outcome": OUTCOME_SKIPPED, "thread_id": None, "signal": "",
                "why": "消息模型未启用"}

    say = log or (lambda *_: None)
    try:
        # 一组图片的平台消息是逐条来的，但属于同一轮、同一件事：
        # 后续图片沿用这一轮已归到的话题线，不再逐张图判主题。
        if has_attachments:
            inherited = store.open_turn_thread(
                chat_id, max_gap_s=float(config.ATTACHMENT_GROUP_GAP_S)
            )
            if inherited:
                ingested = store.ingest(
                    chat_id=chat_id,
                    text=text,
                    platform_message_id=platform_message_id or None,
                    thread_id=inherited,
                )
                say(f"[thread] 图片继承当前轮次的话题线 {inherited[:8]}")
                return {
                    "outcome": OUTCOME_REUSE,
                    "thread_id": inherited,
                    "signal": "attachment_inherit",
                    "why": "同轮图片沿用话题线",
                    "message_id": ingested.get("message_id"),
                    "turn_id": ingested.get("turn_id"),
                }

        # 紧跟前一条的追问（“这12张/刚才/重新说”）沿用上一条线。
        # 不这样做时，实体匹配可能把它拉回上午的旧线，手里却没有刚才那组图。
        if _FOLLOWUP.search(text):
            previous = store.last_thread(chat_id, max_gap_s=120)
            if previous:
                ingested = store.ingest(
                    chat_id=chat_id,
                    text=text,
                    platform_message_id=platform_message_id or None,
                    thread_id=previous,
                )
                say(f"[thread] 追问沿用上一条线 {previous[:8]}")
                return {
                    "outcome": OUTCOME_REUSE,
                    "thread_id": previous,
                    "signal": "followup",
                    "why": "紧跟前一条的追问",
                    "message_id": ingested.get("message_id"),
                    "turn_id": ingested.get("turn_id"),
                }

        # 寒暄/应答不建线：消息仍落库（thread_id=None），但不值得回忆。
        if _is_smalltalk(text):
            ingested = store.ingest(
                chat_id=chat_id,
                text=text,
                platform_message_id=platform_message_id or None,
                thread_id=None,
            )
            say("[thread] 寒暄/应答：不建线（只落库）")
            return {
                "outcome": OUTCOME_SMALLTALK,
                "thread_id": None,
                "signal": "smalltalk",
                "why": "寒暄不建线",
                "message_id": ingested.get("message_id"),
                "turn_id": ingested.get("turn_id"),
            }

        threads = store.list_threads(chat_id)
        router_threads = [
            Thread(t["thread_id"], t.get("title") or "", frozenset(t["entities"]),
                   str(t.get("title_source") or "truncated"))
            for t in threads
        ]
        known = {entity for t in threads for entity in t["entities"]}
        names = entity_names(text, known=known)

        # ★ 回顾型（2026-10-25）："我这几天是不是有点乱""我最近在忙什么"。
        #   它不是新事，也不是寒暄 —— 但如果按默认分支走，会被判成"新话题"，
        #   于是**每问一次就多一条垃圾线**。而垃圾线的"最近一条"在展开里是 1 步，
        #   正好会把用户真正的工作集挤掉（用户 2026-10-25 指出的问题）。
        #   所以：只落库、不建线；回头看的时候由工作集展开来兜。
        from memory.working_set import is_review_query

        if is_review_query(text, known=known):
            ingested = store.ingest(
                chat_id=chat_id,
                text=text,
                platform_message_id=platform_message_id or None,
                thread_id=None,
            )
            say("[thread] 回顾型：不建线（回头由工作集展开兜）")
            return {
                "outcome": OUTCOME_REVIEW,
                "thread_id": None,
                "signal": "review",
                "why": "回顾/自评，不是新话题",
                "message_id": ingested.get("message_id"),
                "turn_id": ingested.get("turn_id"),
            }

        # ★ 连续性：距当前主线最后一条消息过了多久（第 43 节 ④'）
        #
        # ⚠️ 为什么这个必须传：没有它，正常对话会被拆成一堆线 ——
        #    "我把项目文档提交了"这种顺着讲的话，因为没重复实体，会被判成新话题。
        active_id = store.active_thread(chat_id)
        gap_seconds: float | None = None
        if active_id:
            last_at = _parse(store.last_message_at(active_id))
            if last_at is not None:
                gap_seconds = (datetime.now(timezone.utc) - last_at).total_seconds()

        # ★ 延迟确认（2026-10-26）：上一条"没头没尾"的消息建了个候选（heep），
        #   如果这一条**仍然没有强信号**，就并进那条候选并转正。
        #
        #   为什么需要：一条模糊消息不敢归旧线（会把两件事揉一起），
        #   但也不该连说两句就变成两条线。中间隔 ≤ CONTINUITY_GAP_S 时，
        #   "第二条仍然没头没尾"本身就是确认信号。
        from memory import thread_clock

        pending = _recent_heap_line(store, chat_id)
        if pending:
            probe = route(text, threads=router_threads, active_thread_id=None)
            if probe.action == ACTION_NEW and probe.signal in (
                SIGNAL_DEFAULT, SIGNAL_COHESION,
            ):
                ingested = store.ingest(
                    chat_id=chat_id,
                    text=text,
                    platform_message_id=platform_message_id or None,
                    thread_id=pending,
                )
                store.set_active_thread(chat_id, pending)
                thread_clock.touch(store, pending)      # 转正：heap → main
                say(f"[thread] 第二条确认了候选线 {pending[:8]}（转正）")
                return {
                    "outcome": OUTCOME_REUSE,
                    "thread_id": pending,
                    "signal": "heap_confirm",
                    "why": "上一条是模糊候选，这条仍然没头没尾 → 确认是同一条",
                    "message_id": ingested.get("message_id"),
                    "turn_id": ingested.get("turn_id"),
                }

        decision = route(
            text,
            threads=router_threads,
            active_thread_id=active_id,
            gap_seconds=gap_seconds,
        )

        if decision.action == ACTION_REUSE and decision.thread_id:
            thread_id = decision.thread_id
            added = store.add_entities(thread_id, names)
            # ★ 状态链（用户 2026-10-18）：只追加"新出现的状态"
            #   这一句说了什么新进展？（"发了" → "已投递"）
            status = detect_state(text)
            state_added = store.append_state(thread_id, status) if status else False
            # 提到一条线：温度拉满；如果在堆/候补区，就转正/复活（2026-10-26）
            from memory import thread_clock

            revived = thread_clock.touch(store, thread_id)
            say(
                f"[thread] 归到已有线 {thread_id[:8]}（{decision.signal}）"
                + (f"，新增实体 {added}" if added else "")
                + (f"，状态 → {status}" if state_added else "")
                + (f"，从「{revived.get('from')}」转正" if revived.get("promoted") else "")
            )
            outcome = OUTCOME_REUSE
        elif decision.action == ACTION_NEW:
            # ★ 表头（稳定）+ 状态链首项（= 表头）
            #
            # ⚠️ 表头和状态是**两件事**（见 `thread_title.py` 的设计说明）：
            #    · 表头 = "这条线是什么"，**永不改**（`title_overlap` 靠它匹配）
            #    · 状态 = "走到哪一步了"，**只增不减**
            # ★ 表头要标出来源（实体拼接 vs 消息截断）——
            #   截断的**不参与** `title_overlap`，否则澄清率会飙。
            header, title_source = make_header_with_source(text, names)
            # ★ 分区（2026-10-26）：证据够（抽到实体 / 明确换话题）→ 主集；
            #   证据不够 → 进"堆"观察；堆也满了 → **不建线**（只落库）。
            #   为什么不直接建：主集满了就会立刻挤掉你正在聊的线，
            #   而那正是用户加"冗余"要避免的事。
            from memory import thread_clock

            zone = thread_clock.choose_zone(
                store, chat_id, title_source=title_source, signal=decision.signal
            )
            if zone is None:
                thread_id = None
                ingested = store.ingest(
                    chat_id=chat_id,
                    text=text,
                    platform_message_id=platform_message_id or None,
                    thread_id=None,
                )
                say("[thread] 主集与堆都满了 → 不建线（只落库，不挤掉正在聊的线）")
                return {
                    "outcome": OUTCOME_NO_ROOM,
                    "thread_id": None,
                    "signal": decision.signal,
                    "why": "主集与堆都满",
                    "message_id": ingested.get("message_id"),
                    "turn_id": ingested.get("turn_id"),
                }
            thread_id = store.create_thread(
                chat_id, title=header, title_source=title_source,
                entities=names, states=[header] if header else (), zone=zone,
            )
            # ⚠️ 只有**主集**的新线才抢主线；候选线（heap）先不抢 ——
            #    它还没被确认为真话题，抢了主线会让"连续性"把后面的消息都粘过来。
            if zone == "main":
                store.set_active_thread(chat_id, thread_id)
            # 换入一条新线：老线全体降温，超出容量则按 CLOCK 收线
            clock_report = thread_clock.on_new_thread(store, chat_id, thread_id)
            say(
                f"[thread] 新开一条线 {thread_id[:8]}（{decision.signal}，{zone}）"
                f"表头「{header}」 降温{clock_report.get('decayed', 0)}条"
                + (f"，收进候补{len(clock_report.get('moved') or [])}条"
                   if clock_report.get("moved") else "")
            )
            outcome = OUTCOME_NEW
        else:
            thread_id = None
            say(f"[thread] 判不出归属（{decision.signal}）→ 先存着，等澄清后回填")
            outcome = OUTCOME_CLARIFY

        ingested = store.ingest(
            chat_id=chat_id,
            text=text,
            platform_message_id=platform_message_id or None,
            thread_id=thread_id,
        )
        return {
            "outcome": outcome,
            "thread_id": thread_id,
            "signal": decision.signal,
            "why": decision.why,
            "message_id": ingested.get("message_id"),
            "turn_id": ingested.get("turn_id"),
        }
    except Exception as exc:  # noqa: BLE001
        # 旁路出错不影响主路，但**必须留痕**（不许静默失败）
        say(f"[!] 消息模型出错（不影响回复）：{type(exc).__name__}: {exc}")
        return {"outcome": "error", "thread_id": None, "signal": "",
                "why": f"{type(exc).__name__}: {exc}"}

def _recent_heap_line(store: Any, chat_id: str) -> str | None:
    """最近刚建、还没被确认的"候选线"（heap 区、且距最后一条 ≤ CONTINUITY_GAP_S）。

    只取**最新**的那条：延迟确认的语义是"上一条"，不是"任意一条候选"。
    """
    try:
        heaps = store.threads_in_zone(chat_id, "heap")
    except Exception:  # noqa: BLE001
        return None
    if not heaps:
        return None
    now = datetime.now(timezone.utc)
    for thread in reversed(heaps):            # 已按 seq 升序；倒着找最新的
        last = _parse(store.last_message_at(str(thread["thread_id"])))
        if last is None:
            continue
        gap = (now - last).total_seconds()
        if 0 <= gap <= float(_CONTINUITY_GAP_S):
            return str(thread["thread_id"])
        return None                            # 最新那条都太旧了 → 不确认
    return None


def expand_for_query(
    store: MessageStore | None,
    chat_id: str,
    query: str,
    *,
    per_thread: int = 10,
) -> list[dict[str, Any]]:
    """**定向展开**：先判断查询属于哪条线，再从那条线按步长展开。

    ## 为什么必须"定向"（实测逼出来的）

    第一版图展开**永远从当前主线出发**。长链实验
    （`experiments/graph_longchain.py`）证明这样很糟：

    | 查询 | 定向展开 | 无条件展开 |
    |---|---|---|
    | "某公司那个申请到哪一步了" | **10/10 覆盖整条链** | 2/10 + 4 条噪音 |
    | "数学好难"（不该带某公司） | 不展开 → 0 条某公司 | **硬带 2 条某公司** |

    **"无条件展开"错在假设"当前主线就是用户问的"。**

    而第 42 节图设计的本意是：
    > 跨会话检索负责**找到门**；关系图负责**进门后恢复房间之间的联系**。

    "找到门"= 这一行（用 `thread_router` 判断查询属于哪条线）；
    "进门后"= 再展开。**判不到门就不进门**（返回空列表）。

    ## 返回值

    `list[GraphHit]`。判不到线时返回**空列表** —— 调用方据此"不做补充"，
    这正是"数学好难"不该带某公司的原因。
    """
    if store is None or not (query or "").strip():
        return []
    try:
        threads = store.list_threads(chat_id)
        if not threads:
            return []
        router_threads = [
            Thread(t["thread_id"], t.get("title") or "", frozenset(t["entities"]))
            for t in threads
        ]
        decision = route(
            query, threads=router_threads, active_thread_id=store.active_thread(chat_id)
        )
        # ★ 判不到门 → 不展开（这是关键，别"没有门也硬进"）
        if decision.action != ACTION_REUSE or not decision.thread_id:
            return []
        # ★ 定向成功 → **直接取那条线的最近 N 条**，不需要图。
        #
        # 为什么这里反而**不用** `expand_by_graph`：
        #
        #   图的语义是"从圆心出发，d=1 覆盖其他支线"。但查询**已经定向**之后，
        #   其他线全是噪音（实测：过滤前会混进"我在复习数学"）。
        #   而把其他线滤掉后，图就退化成"按 position 取" ——
        #   那还不如直接按线取（能取到整条链，不受 radius 限制）。
        #
        #   实测：`radius=3` 只取到 position 0/1/2 三条，
        #   而用户问"到哪一步了"需要**整条链**（5 条）。
        #   **半径是为"跨线"设计的，线内不需要它。**
        return store.messages_of_thread(
            decision.thread_id, limit=per_thread, newest_first=True
        )
    except Exception:  # noqa: BLE001
        return []