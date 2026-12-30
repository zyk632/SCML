"""主动消息的运行时（2026-11-02）。

## 它解决什么

`proactive.py` 是纯函数，`loop.py` 负责把它接进真实进程：

- **收消息钩子**：`TenantRouter.handle()` 每收到一句就调 `note_user_message()`，
  重置基准、重新排期；
- **主循环**：`run_service` 每秒醒一次（读控制命令/写状态），
  这里只多做一个"内存里比较时间"的动作，**不额外查库**；
- **发送**：注入 `sender`；现在默认 `None`（只记 `would_send`，不真的发）。

## 开销

`next_wakeout()` 读的是**内存里的缓存**（排期表存在 `_due`），
只有排期变化（收到消息、发过、丢弃）才会 `_dirty=True` 触发一次重载。
所以每秒的判断是"比较两个时间"，不是查库。
"""

from __future__ import annotations

import threading
from datetime import datetime
from typing import Any, Callable

from scheduler import proactive as rules


class ProactiveLoop:
    def __init__(self, *, store: Any = None, sender: Callable[[str, str], Any] | None = None,
                 content: Callable[[str, dict[str, Any], dict[str, Any]], str] | None = None,
                 log: Callable[[str], None] | None = None) -> None:
        self._store = store
        self.sender = sender
        self.content = content or _default_content
        self.log = log or (lambda _msg: None)
        self._lock = threading.Lock()
        self._due: list[tuple[str, datetime]] = []
        self._dirty = True
        self._enabled: bool | None = None
        self._config_checked_at: datetime | None = None

    # ------------------------------------------------------------ 基础
    def store(self):
        if self._store is None:
            from store.proactive_store import ProactiveStore

            self._store = ProactiveStore()
        return self._store

    def enabled(self, now: datetime | None = None) -> bool:
        """总开关（带 30 秒缓存，避免每秒读库）。"""
        moment = now or rules.now_local()
        with self._lock:
            fresh = (self._config_checked_at is not None
                     and (moment - self._config_checked_at).total_seconds() < 30)
            if self._enabled is not None and fresh:
                return self._enabled
        try:
            value = bool(self.store().typed_config().get("enabled"))
        except Exception as exc:  # noqa: BLE001 —— 配置读不出来就当关着
            self.log(f"[proactive] 读配置失败：{type(exc).__name__}: {exc}")
            value = False
        with self._lock:
            self._enabled = value
            self._config_checked_at = moment
        return value

    def invalidate(self) -> None:
        """配置或排期变了：下次判断时重读。"""
        with self._lock:
            self._dirty = True
            self._enabled = None
            self._config_checked_at = None

    # ------------------------------------------------------------ 收消息
    def note_user_message(self, chat_id: str, text: str, *, owner_id: str = "",
                          now: datetime | None = None) -> dict[str, Any] | None:
        """用户说了一句：重排期。**任何异常都不许影响聊天主路**。"""
        if not chat_id:
            return None
        try:
            if not self.enabled(now):
                return None
            state = rules.on_user_message(self.store(), chat_id, text,
                                          owner_id=owner_id, now=now)
            self.invalidate()
            return state
        except Exception as exc:  # noqa: BLE001
            self.log(f"[proactive] 排期失败（不影响聊天）：{type(exc).__name__}: {exc}")
            return None

    # ------------------------------------------------------------ 调度
    def _refresh(self) -> None:
        try:
            states = self.store().list_states(limit=200)
        except Exception as exc:  # noqa: BLE001
            self.log(f"[proactive] 读状态失败：{type(exc).__name__}: {exc}")
            states = []
        due: list[tuple[str, datetime]] = []
        for state in states:
            moment = rules.parse_dt(str(state.get("next_due_at") or ""))
            if moment is not None:
                due.append((state["chat_id"], moment))
        with self._lock:
            self._due = due
            self._dirty = False

    def _due_snapshot(self) -> list[tuple[str, datetime]]:
        with self._lock:
            dirty = self._dirty
        if dirty:
            self._refresh()
        with self._lock:
            return list(self._due)

    def next_wakeout(self, now: datetime | None = None) -> float:
        """下一次该醒多久（秒）。关着就一小时醒一次看配置。"""
        moment = now or rules.now_local()
        if not self.enabled(moment):
            return 300.0
        snapshot = self._due_snapshot()
        if not snapshot:
            return 300.0
        # 远场：每小时醒一次；近场：最多 60 秒；已到点：立刻醒（但要留出 0.2 秒，
        # 否则 wait(0) 会变成忙等）。
        smallest = min((due - moment).total_seconds() for _chat, due in snapshot)
        if smallest <= 0:
            return 0.2
        if smallest > 3600:
            return 3600.0
        if smallest > 60:
            return 60.0
        return max(1.0, float(smallest))

    def maybe_tick(self, now: datetime | None = None) -> list[dict[str, Any]]:
        """到点就发（或记 would_send）。没到点什么都不做。"""
        moment = now or rules.now_local()
        if not self.enabled(moment):
            return []
        snapshot = self._due_snapshot()
        if not snapshot:
            return []
        if all(due > moment for _chat, due in snapshot):
            return []
        try:
            actions = rules.tick(self.store(), now=moment, sender=self.sender,
                                 content=self.content)
        except Exception as exc:  # noqa: BLE001 —— 发送失败不能拖垮服务
            self.log(f"[proactive] tick 失败：{type(exc).__name__}: {exc}")
            return []
        if actions:
            self.invalidate()
        return actions


def _default_content(chat_id: str, state: dict[str, Any], cfg: dict[str, Any]) -> str:
    """默认内容：工作集/记忆线索 → 时段寒暄 → 空串（这次不发）。"""
    try:
        from agent.proactive_text import compose
        from store.paths import tenant_db
        from service.tenants import tenant_name

        from store.proactive_store import ProactiveStore

        return compose(chat_id=chat_id, db_path=tenant_db(tenant_name(chat_id)),
                       store=ProactiveStore())
    except Exception:  # noqa: BLE001 —— 内容失败就当"没得聊"
        return ""


_LOOP: ProactiveLoop | None = None


def get_loop() -> ProactiveLoop:
    global _LOOP
    if _LOOP is None:
        _LOOP = ProactiveLoop()
    return _LOOP
