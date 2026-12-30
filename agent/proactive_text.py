"""主动消息的内容生成（2026-11-02）。

## 原则

**空手不开口**：检索不到值得提的线索，就退化成寒暄；寒暄也只按时段说一句，
不硬找话题（"随机聊一句"是最容易让人反感的）。

优先级：

1. **还没聊完的线**：最近 7 天有更新的线，且不是刚聊过的（40 分钟以内不提）；
   → "后来那个「X」怎么样了"
2. **久未提起但重要的记忆**：importance ≥ 0.65、超过 3 天没被用过；
   → "突然想起你说过 X，还算数吗"
3. **时段寒暄**（兜底）：
   - 11:00–13:30 吃了吗
   - 17:30–19:30 晚饭
   - 21:00–23:30 在干嘛
   - 其余时间：不寒暄（宁可这次不发）

## 硬约束

- 一条消息 ≤ 2 个气泡、总长 ≤ 60 字；
- 不重复最近 5 次说过的话（精确或高相似度都不行）；
- 不追问第二个问题（主动消息是"抛一句"，不是"审问"）。
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta
from typing import Any

MAX_CHARS = 60
RECENT_TEXTS = 5
THREAD_FRESH_DAYS = 7
THREAD_COOLDOWN_MINUTES = 40
MEMORY_MIN_IMPORTANCE = 0.65
MEMORY_IDLE_DAYS = 3

_GREETINGS: dict[str, tuple[str, ...]] = {
    "morning": ("早，吃了吗", "早啊，今天起得早", "起了没"),
    "noon": ("吃了吗", "午饭吃了没", "中午吃的啥"),
    "evening": ("晚饭吃了吗", "晚上吃点啥", "吃过了没"),
    "night": ("在干嘛呢", "还没睡？", "这会儿忙什么呢"),
}


def _slot(moment: datetime) -> str:
    hour = moment.hour
    if 6 <= hour < 10:
        return "morning"
    if 11 <= hour < 14:
        return "noon"
    if 17 <= hour < 20:
        return "evening"
    if 21 <= hour < 24:
        return "night"
    return ""


def _short(text: Any, limit: int = 18) -> str:
    clean = " ".join(str(text or "").split())
    return clean[:limit].rstrip("，。、；：") 


def _similar(a: str, b: str) -> bool:
    """两条消息像不像：去空白后，一条是另一条的子串，或公共前缀 ≥8 字。"""
    left = "".join(a.split())
    right = "".join(b.split())
    if not left or not right:
        return False
    if left in right or right in left:
        return True
    common = 0
    for one, two in zip(left, right):
        if one != two:
            break
        common += 1
    return common >= 8


def recent_texts(store: Any, chat_id: str, limit: int = RECENT_TEXTS) -> list[str]:
    texts: list[str] = []
    for event in store.list_events(chat_id=chat_id, limit=20):
        if event.get("kind") not in {"sent", "would_send"}:
            continue
        text = str((event.get("detail") or {}).get("text") or "")
        if text:
            texts.append(text)
        if len(texts) >= limit:
            break
    return texts


_TITLE_NOISE = "。！？，、；：“”‘’（）()《》…~-— 　"


def _thread_title(text: Any, limit: int = 12) -> str:
    """把线的标题整理成能塞进「」的样子（实测标题常是用户原话，直接塞会读着别扭）。"""
    clean = "".join(ch for ch in str(text or "") if ch not in _TITLE_NOISE)
    clean = " ".join(clean.split())
    return clean[:limit]


def _thread_hint(db_path: Any, chat_id: str, now: datetime) -> tuple[str, str] | None:
    """还没聊完的线。"""
    try:
        from store.message_store import MessageStore

        store = MessageStore(db_path)
        threads = store.list_threads(chat_id)
    except Exception:  # noqa: BLE001 —— 内容生成失败就退化成寒暄
        return None
    for thread in threads:
        title = _thread_title(thread.get("title"))
        updated = str(thread.get("updated_at") or "")
        if not title:
            continue
        try:
            moment = datetime.fromisoformat(updated)
        except ValueError:
            continue
        if moment.tzinfo:
            moment = moment.replace(tzinfo=None)
        age = now - moment
        if age < timedelta(minutes=THREAD_COOLDOWN_MINUTES):
            continue          # 刚聊过，别提
        if age > timedelta(days=THREAD_FRESH_DAYS):
            continue          # 太久了，像翻旧账
        if title.endswith(("吗", "呢", "什么", "怎么", "多少", "哪")):
            return "上次你问的那个事，后来有下文吗", ""
        return f"后来你提的「{title}」，怎么样了", ""
    return None


def _natural(text: Any) -> str:
    """把卡片里"用户…"的说法换成第二人称——这是发给对方看的话。"""
    clean = " ".join(str(text or "").split())
    for prefix in ("用户说", "用户提到", "用户曾经", "用户", "对方"):
        if clean.startswith(prefix):
            clean = clean[len(prefix):].lstrip("，, ")
    if clean.startswith("想"):
        clean = "你" + clean
    elif not clean.startswith("你"):
        clean = "你" + clean
    return clean


def _memory_hint(db_path: Any, now: datetime) -> tuple[str, str] | None:
    """久未提起但当时重要的记忆。返回（句子, 卡片 id）。"""
    try:
        from store.condensed_store import CondensedStore

        cards = CondensedStore(db_path).list_all(include_rejected=False)
    except Exception:  # noqa: BLE001
        return None
    candidates = []
    for card in cards:
        summary = _short(card.get("summary"), 16)
        if not summary:
            continue
        if float(card.get("importance") or 0) < MEMORY_MIN_IMPORTANCE:
            continue
        # ⚠️ 表里没有 last_used_at；用 last_validated（touch_usage 会刷新它），
        #    否则"用过的记忆"永远看起来是老的，会被反复提起。
        last_used = str(card.get("last_validated") or card.get("created_at") or "")
        try:
            moment = datetime.fromisoformat(last_used)
        except ValueError:
            continue
        if moment.tzinfo:
            moment = moment.replace(tzinfo=None)
        if now - moment < timedelta(days=MEMORY_IDLE_DAYS):
            continue
        candidates.append((float(card.get("importance") or 0), summary,
                           str(card.get("id") or "")))
    if not candidates:
        return None
    candidates.sort(reverse=True)
    _importance, _summary, card_id = candidates[0]
    return f"突然想起你说过「{_natural(_summary)}」，还算数吗", card_id


def compose(*, chat_id: str, db_path: Any, store: Any,
            now: datetime | None = None, rng: random.Random | None = None) -> str:
    """生成一条主动消息。**返回空串表示这次不发**。"""
    moment = now or datetime.now()
    rng = rng or random.Random()
    history = recent_texts(store, chat_id)

    for builder in (_thread_hint, _memory_hint):
        try:
            found = builder(db_path, chat_id, moment) if builder is _thread_hint \
                else builder(db_path, moment)
        except Exception:  # noqa: BLE001
            found = None
        if not found:
            continue
        hint, card_id = found
        hint = hint[:MAX_CHARS]
        if any(_similar(hint, old) for old in history):
            continue
        if card_id:
            # 用过的记忆要打标记，否则同一条"做饭"会被反复提起
            try:
                from store.condensed_store import CondensedStore

                CondensedStore(db_path).touch_usage(card_id)
            except Exception:  # noqa: BLE001
                pass
        return hint

    slot = _slot(moment)
    if not slot:
        return ""
    choices = list(_GREETINGS[slot])
    rng.shuffle(choices)
    for text in choices:
        if not any(_similar(text, old) for old in history):
            return text
    return ""
