"""跨会话时间线：回答“上次说到哪 / 最近聊了什么”（2026-10-23）。

## 边界

- 不是检索器：不做相似度，只按**发生时间**排；
- 不替代 L2：每条事件仍然指回 L2 卡和 L0 原话；
- 只在连续性问题里注入：普通“在吗/写个排序”不带时间线，避免噪音；
- 零 LLM：时间/会话从 L0 来源解析，摘要直接用 L2 卡。
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

_CONTINUITY_RE = re.compile(
    r"上次|上回|之前|以前|最近|后来|说到哪|聊到哪|讲到哪|"
    r"还记得|那次|那天|当时|接着|继续聊|我们聊"
)


def is_continuity_query(text: str) -> bool:
    """这句话是不是在问“之前/上次”？"""
    return bool(_CONTINUITY_RE.search(text or ""))


def _parse_dt(value: object) -> datetime | None:
    if not value:
        return None
    try:
        text = str(value).replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone()
    except (TypeError, ValueError):
        return None


class Timeline:
    def __init__(self, log_store, condensed_store, timeline_store) -> None:
        self.log_store = log_store
        self.condensed_store = condensed_store
        self.store = timeline_store

    def refresh(self) -> int:
        """从 L2 卡重建/更新事件；幂等。返回事件数。"""
        cards = self.condensed_store.list_all(include_rejected=False)
        written = 0
        active: set[str] = set()
        for card in cards:
            if card.get("domain") == "l1_stat":
                continue
            summary = str(card.get("summary") or "").strip()
            if not summary:
                continue
            active.add(str(card.get("id")))
            source_refs = [str(x) for x in (card.get("source_refs") or []) if x]
            event_at = str(card.get("created_at") or "")
            session_id = str((card.get("meta") or {}).get("session_id") or "") or None
            # 用最早一条 L0 来源的 timestamp/session 作为“发生时间/会话”，
            # 因为 L2 的 created_at 是巩固时间，不是对话时间。
            for memory_id in source_refs:
                try:
                    record = self.log_store.get(memory_id)
                except Exception:  # noqa: BLE001
                    record = None
                if record:
                    event_at = str(record.get("timestamp") or event_at)
                    session_id = str(record.get("session_id") or session_id or "") or None
                    break
            self.store.upsert(
                str(card.get("id")),
                event_at,
                session_id,
                summary,
                source_refs,
                str(card.get("principle") or "") or None,
            )
            written += 1
        # 来源被拒绝/删除后，派生事件不能继续出现（审计 P1-3）。
        self.store.delete_missing(active)
        return written

    def recent(self, *, limit: int = 6, days: int | None = 7) -> list[dict]:
        events = self.store.recent(limit=max(limit, 1))
        if days is None:
            return events
        cutoff = datetime.now(timezone.utc).astimezone() - timedelta(days=int(days))
        out = []
        for event in events:
            dt = _parse_dt(event.get("event_at"))
            if dt is None or dt >= cutoff:
                out.append(event)
        return out

    def block(self, *, limit: int = 6, days: int | None = 7) -> dict:
        events = self.recent(limit=limit, days=days)
        if not events:
            return {"block": "", "events": 0}
        lines = ["【跨会话时间线（较早→较近，帮助接上“上次说到哪”）】"]
        for event in events:
            stamp = str(event.get("event_at") or "")[:16].replace("T", " ")
            summary = str(event.get("summary") or "").replace("\n", " ")[:160]
            lines.append(f"- {stamp}：{summary}")
        return {"block": "\n".join(lines), "events": len(events)}
