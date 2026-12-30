"""主动消息的调度核心（2026-11-02）。

## 规则（全部是纯函数，可以单独测）

1. 基准 = 用户**最后一条消息**的时间；
2. 偏移 = 随机区间（默认 30~180 分钟）；**忙**的时候乘 2.5 并至少 2 小时；
3. 目标 = 基准 + 偏移；如果用户说了"忙到 X 点"，目标不早于 X 点；
4. **整点检查**：目标落在某个整点之前 → 那一次检查就发（整点 + 2~13 分钟抖动）；
   目标离检查点不到 10 分钟 → 也直接等它到点（不白等一小时）；
5. 发送时刻**永远不落在 5 的倍数**（23:00 / 23:05 / 23:30 这种太假）；
6. 静默时段（默认 23:30–09:00）→ **丢弃这一次**，不顺延到早上；
7. 每天上限、未回复冷却、连续未回复停发；
8. 发过一次之后**不再自动排下一次**，必须等用户再说话（防连发）。

## 近场检查

`next_wake_seconds()` 决定下一次醒来的间隔：远场 ≤ 1 小时（整点兜底），
近场 ≤ `near_poll_seconds`（默认 60 秒）。所以平时几乎不花 CPU，
临近要发时才变成分钟级检查。
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

# 明确"忙"的说法（宁可窄：漏了只是少等一会儿，宽了会漏掉该说的话）
_BUSY_CUES = (
    "在忙", "忙呢", "忙着", "加班", "开会", "赶工", "赶进度", "干活", "忙一天",
    "先不聊", "回头聊", "晚点聊", "别等我", "忙完再说", "事有点多", "有点忙",
)
_BUSY_DONE_CUES = ("忙完了", "开完会", "忙完啦", "闲下来了", "现在有空", "不忙了")


def now_local() -> datetime:
    return datetime.now(timezone.utc).astimezone().replace(tzinfo=None)


def parse_dt(text: str) -> datetime | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        value = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return value.replace(tzinfo=None) if value.tzinfo else value


def iso(value: datetime | None) -> str:
    return value.replace(microsecond=0).isoformat() if value else ""


def detect_busy(text: str, now: datetime | None = None) -> tuple[bool, datetime | None]:
    """识别"我在忙"。只认明确说法，不做语义推测。

    返回（是否忙, 忙到什么时候）。时间只解析"X 点"这种最直白的写法。
    """
    raw = str(text or "")
    if any(cue in raw for cue in _BUSY_DONE_CUES):
        return False, None
    if not any(cue in raw for cue in _BUSY_CUES):
        return False, None

    moment = now or now_local()
    for hour_word, hour in (("九点", 21), ("10点", 22), ("十点", 22), ("十一点", 23)):
        if hour_word in raw:
            until = moment.replace(hour=hour, minute=0, second=0, microsecond=0)
            if until <= moment:
                until += timedelta(days=1)
            return True, until
    return True, None


def in_quiet(moment: datetime, cfg: dict[str, Any]) -> bool:
    def minutes(text: str, fallback: int) -> int:
        try:
            hour, minute = str(text).split(":")
            return int(hour) * 60 + int(minute)
        except (ValueError, AttributeError):
            return fallback

    start = minutes(cfg.get("quiet_start", "23:30"), 23 * 60 + 30)
    end = minutes(cfg.get("quiet_end", "09:00"), 9 * 60)
    current = moment.hour * 60 + moment.minute
    if start == end:
        return False
    if start < end:
        return start <= current < end
    return current >= start or current < end     # 跨零点


def sample_offset(cfg: dict[str, Any], *, busy: bool,
                  rng: random.Random) -> float:
    """采样偏移（分钟）。忙的时候整体放大并抬下限。"""
    low = float(cfg.get("offset_min", 30))
    high = float(cfg.get("offset_max", 180))
    if high < low:
        low, high = high, low

    # 70% 均匀（"想起来就说"），30% 重尾（"忙完才来"）
    if rng.random() < 0.7:
        offset = rng.uniform(low, high)
    else:
        offset = min(high * 2.5, max(low, rng.lognormvariate(4.6, 0.55)))

    if busy:
        offset = max(offset * float(cfg.get("busy_multiplier", 2.5)),
                     float(cfg.get("busy_floor_min", 120)))
        offset = min(offset, 8 * 60)
    return offset


def _next_hour(moment: datetime) -> datetime:
    return moment.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)


def _not_round(moment: datetime) -> datetime:
    """把发送时刻挪开 5 的倍数（23:00 / 23:05 / 23:30 都算太假）。"""
    guard = 0
    while moment.minute % 5 == 0 and guard < 5:
        moment += timedelta(minutes=1)
        guard += 1
    return moment


def compute_send_at(target: datetime, base: datetime, cfg: dict[str, Any],
                    rng: random.Random) -> datetime:
    """按"整点检查"规则算出真正要发的时刻。"""
    lookahead = int(cfg.get("lookahead_min", 10))
    jitter_low = int(cfg.get("jitter_min", 2))
    jitter_high = max(jitter_low, int(cfg.get("jitter_max", 13)))
    cursor = _next_hour(base)
    while True:
        if target <= cursor:
            return _not_round(cursor + timedelta(minutes=rng.randint(jitter_low, jitter_high)))
        if (target - cursor) <= timedelta(minutes=lookahead):
            return _not_round(target + timedelta(minutes=rng.randint(jitter_low, jitter_high)))
        cursor += timedelta(hours=1)


def plan_next(state: dict[str, Any], cfg: dict[str, Any], *,
              now: datetime, rng: random.Random) -> dict[str, Any]:
    """用户说完一句话之后，算好下一次的基准、目标、发送时刻。"""
    base = now
    busy, busy_until = detect_busy(str(state.get("last_text") or ""), now)
    offset = sample_offset(cfg, busy=busy, rng=rng)
    target = base + timedelta(minutes=offset)
    if busy_until and busy_until > target:
        target = busy_until
    send_at = compute_send_at(target, base, cfg, rng)
    return {
        "base_at": iso(base),
        "target_at": iso(target),
        "next_due_at": iso(send_at),
        "offset_minutes": round(offset, 1),
        "busy": busy,
        "busy_until": iso(busy_until) if busy_until else "",
        "reason": ("忙" if busy else "普通") + f" · 偏移 {round(offset)} 分钟",
    }


def evaluate(state: dict[str, Any], cfg: dict[str, Any], *,
             now: datetime) -> dict[str, Any]:
    """到点了能不能发。返回 {action, reason}。

    action:
        `send`  该发了
        `wait`  还没到（附 seconds）
        `drop`  这次不发了（附 reason）
        `idle`  根本没有排期
    """
    if not cfg.get("enabled"):
        return {"action": "idle", "reason": "总开关关着"}
    paused = parse_dt(str(state.get("paused_until") or ""))
    if paused and paused > now:
        return {"action": "drop", "reason": "用户说过别主动"}
    due = parse_dt(str(state.get("next_due_at") or ""))
    if due is None:
        return {"action": "idle", "reason": "没有排期（等用户说话）"}
    if now < due:
        return {"action": "wait", "seconds": (due - now).total_seconds()}

    if in_quiet(now, cfg):
        return {"action": "drop", "reason": "静默时段"}
    if int(state.get("today_count") or 0) >= int(cfg.get("daily_cap", 2)):
        return {"action": "drop", "reason": "今日已达上限"}
    unanswered = int(state.get("unanswered") or 0)
    if unanswered >= int(cfg.get("unanswered_stop", 2)):
        return {"action": "drop", "reason": "连续未回复，先停"}

    last_send = parse_dt(str(state.get("last_send_at") or ""))
    cooldown_hours = int(cfg.get("unanswered_cooldown_hours", 24))
    if last_send and unanswered > 0 and (now - last_send) < timedelta(hours=cooldown_hours):
        return {"action": "drop", "reason": f"上次主动还没被回（{cooldown_hours}h 内不连发）"}

    return {"action": "send", "at": iso(now)}


def next_wake_seconds(state: dict[str, Any], *, now: datetime,
                      near_poll_seconds: int = 60) -> float:
    """下一次该醒多久：远场对齐整点（≤1 小时），近场 ≤ near_poll_seconds。"""
    due = parse_dt(str(state.get("next_due_at") or ""))
    if due is None:
        return 3600.0
    remaining = (due - now).total_seconds()
    if remaining <= 0:
        return 0.0
    if remaining > 3600:
        return min(3600.0, remaining)
    if remaining > near_poll_seconds:
        # 近场：逐步逼近，避免"整点醒一次然后干等 50 分钟"
        return float(min(near_poll_seconds, remaining))
    return max(1.0, float(remaining))


def on_user_message(store: Any, chat_id: str, text: str, *, owner_id: str = "",
                    now: datetime | None = None,
                    rng: random.Random | None = None) -> dict[str, Any]:
    """用户说了一句话：重置基准、重新排期。"""
    moment = now or now_local()
    rng = rng or random.Random()
    state = store.ensure_state(chat_id, owner_id=owner_id)
    cfg = store.typed_config(owner_id=owner_id)

    if not cfg.get("enabled"):
        # 关着就不排期：页面上"下次预定"应该是空的，而不是一个永远不会执行的时刻
        store.update_state(chat_id, last_user_at=iso(moment), next_due_at="",
                           base_at=iso(moment), note="总开关关着")
        return store.get_state(chat_id) or {}

    busy, busy_until = detect_busy(text, moment)
    planning_input = {"last_text": text}
    plan = plan_next(planning_input, cfg, now=moment, rng=rng)

    fields: dict[str, Any] = {
        "base_at": plan["base_at"],
        "target_at": plan["target_at"],
        "next_due_at": plan["next_due_at"],
        "last_user_at": iso(moment),
        "unanswered": 0,
        "busy": busy,
        "busy_until": plan["busy_until"],
        "busy_set_at": iso(moment) if busy else "",
        "note": plan["reason"],
    }
    if str(state.get("day") or "") != moment.strftime("%Y-%m-%d"):
        fields["day"] = moment.strftime("%Y-%m-%d")
        fields["today_count"] = 0

    # 算出来就落在静默时段 → 直接丢弃，不排期（排了也会被 evaluate 丢掉，
    # 但页面上留一个"半夜的预定时刻"只会让人误会）。
    send_at = parse_dt(str(plan["next_due_at"]))
    if send_at is not None and in_quiet(send_at, cfg):
        fields["next_due_at"] = ""
        fields["note"] = "静默时段，本次不排期"
        store.update_state(chat_id, **fields)
        store.log_event(chat_id, "dropped_quiet", {
            "would_be": plan["next_due_at"],
            "offset_minutes": plan["offset_minutes"],
        })
        return store.get_state(chat_id) or {}

    store.update_state(chat_id, **fields)
    store.log_event(chat_id, "armed", {
        "offset_minutes": plan["offset_minutes"],
        "target_at": plan["target_at"],
        "next_due_at": plan["next_due_at"],
        "busy": busy,
    })
    return store.get_state(chat_id) or {}


def tick(store: Any, *, now: datetime | None = None,
         sender: Callable[[str, str], Any] | None = None,
         rng: random.Random | None = None,
         content: Callable[[str, dict[str, Any], dict[str, Any]], str] | None = None
         ) -> list[dict[str, Any]]:
    """扫一遍所有会话，该发的发。

    `sender` 为 None 时（还没接发送通道）：只记一条 `would_send` 并把排期清掉，
    **不会**假装发过（不涨计数、不写 last_send_at）。
    """
    moment = now or now_local()
    rng = rng or random.Random()
    actions: list[dict[str, Any]] = []
    for state in store.list_states(limit=200):
        cfg = store.typed_config(owner_id=state.get("owner_id") or "")
        decision = evaluate(state, cfg, now=moment)
        if decision["action"] in {"idle", "wait"}:
            continue
        chat_id = state["chat_id"]
        if decision["action"] == "drop":
            store.log_event(chat_id, "dropped", {"reason": decision["reason"]})
            store.update_state(chat_id, next_due_at="", note=decision["reason"])
            actions.append({"chat_id": chat_id, "action": "drop",
                            "reason": decision["reason"]})
            continue

        message = content(chat_id, state, cfg) if content else build_message(state, cfg)
        if not message:
            # 内容生成说"这次没得聊" → 放弃这一次，不硬发（空手不开口）
            store.log_event(chat_id, "dropped_empty", {"reason": "没有合适的线索"})
            store.update_state(chat_id, next_due_at="", note="没有合适的线索，本次不发")
            actions.append({"chat_id": chat_id, "action": "drop_empty"})
            continue
        if sender is None:
            store.log_event(chat_id, "would_send", {"text": message})
            store.update_state(chat_id, next_due_at="", note="未接发送通道")
            actions.append({"chat_id": chat_id, "action": "would_send",
                            "text": message})
            continue
        sender(chat_id, message)
        store.log_event(chat_id, "sent", {"text": message})
        store.update_state(
            chat_id,
            last_send_at=iso(moment),
            last_initiated_at=iso(moment),
            next_due_at="",
            unanswered=int(state.get("unanswered") or 0) + 1,
            today_count=int(state.get("today_count") or 0) + 1,
            note="已发送（等回信）",
        )
        actions.append({"chat_id": chat_id, "action": "sent", "text": message})
    return actions


def build_message(state: dict[str, Any], cfg: dict[str, Any]) -> str:
    """v1 的占位内容：接上记忆检索之后换成"挑一条久未提起的线索"。

    现在**故意不做随机闲聊**——先让整条链路可测，内容单独迭代。
    """
    return "（主动消息占位：等接入记忆线索后再生成）"
