"""按 QQ 会话分租户：**每个测试人员一个独立库**。

## 为什么需要这一层

用户明确要求：

> **"别人测试的数据和我的数据肯定是得分开的"**

原来的 `--user` 是**进程级**隔离：一个进程一个库。但官方 QQ 机器人是**一个 AppID
一个 bot**，3~4 个测试人员同时私聊它时，所有消息都进同一个进程 —— 如果只建一个
`ScmlMind`，所有人的长期记忆会落进同一个 `store.db`。

所以这里按 `chat_id` 分租户：

```
c2c:<user_openid>      → data/users/c2c_<openid>/store.db
group:<group_openid>   → data/users/group_<openid>/store.db
```

- **同一个人**的私聊 → 一个租户（跨会话记忆仍然成立）
- **不同的人** → 不同租户（数据不混）
- **同一个群**的所有人 → 一个租户（群本来就是共享会话；回复发到群里）

## 并发

一个全局 `ChatDispatcher`（同会话串行、跨会话并发），
每个租户有自己的 `MindAdapter` / `Mind` / 数据库。
嵌入模型是**进程内共享**的（`embedding._LOCAL_MODEL_CACHE`），不会每个租户加载一份。

## 代价

- 每个租户一个 SQLite 库、一个 Consolidator；4 个租户 ≈ 4 个小库，内存可忽略；
- 租户**懒创建**：第一次收到某个人的消息才建库（不会启动时扫一堆空库）；
- 群聊所有人共用一个租户是**有意的**：群里大家看到同一份回复，记忆本来就该共享。

⚠️ 租户名来自 openid（自动生成，不好看）。要改成可读名字，后面可以在
`data/tenants.json` 里加映射；本版先保证**不混数据**。
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Callable

import config
from im_adapter import MindAdapter
from memory.scml_mind import build_mind
from service.dispatch import ChatDispatcher
from service.scheduler import IdleConsolidator


def tenant_name(chat_id: str) -> str:
    """`c2c:ABC` → `c2c_ABC`；`group:G1` → `group_G1`。

    openid 只含字母数字和少量符号；这里再过滤一次，防止路径穿越。
    """
    kind, _, target = str(chat_id or "").partition(":")
    kind = kind if kind in {"c2c", "group"} else "c2c"
    safe = "".join(ch for ch in target if ch.isalnum() or ch in "-_")
    return f"{kind}_{safe or 'unknown'}"


def safe_tenant_name(name: str) -> str:
    """别名也要过滤（别名来自 JSON 文件，不能直接拼路径）。"""
    safe = "".join(ch for ch in str(name or "") if ch.isalnum() or ch in "-_")
    return safe or "unknown"


class TenantRouter:
    """把不同 `chat_id` 路由到各自的 MindAdapter / 数据库。"""

    def __init__(
        self,
        *,
        platform: Any,
        data_root: str | Path,
        llm: Any,
        embedder: Any,
        log: Callable[[str], None] = print,
        workers: int = 4,
        max_pending_per_chat: int = 20,
        message_model_enabled: bool | None = None,
        aliases: dict[str, str] | None = None,
    ) -> None:
        self.platform = platform
        self.data_root = Path(data_root)
        self.data_root.mkdir(parents=True, exist_ok=True)
        self.llm = llm
        self.embedder = embedder
        self.log = log
        # 可选映射：把某个 openid / 整个 chat_id 指到已有租户名。
        # 用途：用户自己原来在 `default` 库里聊过，换到租户模式后想接着用。
        self.aliases = dict(aliases or {})
        # ★ Java 式共享基类库：所有租户只读同一份 `data/shared/store.db`。
        # 私有库仍是每个用户/群一个；共享库**不自动写入**用户对话。
        from store.condensed_store import CondensedStore

        self.shared_db_path = self.data_root.parent / "shared" / "store.db"
        self.shared_db_path.parent.mkdir(parents=True, exist_ok=True)
        self.shared_condensed_store = CondensedStore(self.shared_db_path)

        if message_model_enabled is None:
            import config

            message_model_enabled = config.MESSAGE_MODEL_ENABLED
        self.message_model_enabled = bool(message_model_enabled)

        self._lock = threading.RLock()
        self._adapters: dict[str, MindAdapter] = {}
        self.dispatcher = ChatDispatcher(
            self.handle,
            workers=workers,
            max_pending_per_chat=max_pending_per_chat,
            log=log,
            interrupt_callback=self.notify_interjection,
        )
        import config as _config

        self.scheduler: IdleConsolidator | None = None
        if _config.CONSOLIDATE_IDLE_ENABLED:
            self.scheduler = IdleConsolidator(
                lambda: list(self._adapters.values()),
                interval_s=_config.CONSOLIDATE_SCAN_INTERVAL_S,
                idle_s=_config.CONSOLIDATE_IDLE_MINUTES * 60.0,
                log=log,
            )
        self._started = False

    # ------------------------------------------------------------ 生命周期

    def start(self) -> None:
        self.platform.start(self.dispatcher.submit)
        if self.scheduler is not None:
            self.scheduler.start()
        self._started = True
        self.log(
            f"[tenant] 已启动：{self.dispatcher.stats()['workers']} 个会话工作线程；"
            "每个 QQ 会话自动分独立库"
        )

    def stop(
        self,
        *,
        drain_timeout: float = 15.0,
        consolidate_timeout: float = 45.0,
        announce: str = "",
    ) -> dict[str, Any]:
        if announce:
            self.announce(announce)
        if self.scheduler is not None:
            self.scheduler.stop()
        if self._started:
            self.platform.stop()
        drained = self.dispatcher.close(timeout=drain_timeout)
        consolidation = self._shutdown_tenants(consolidate_timeout)
        self._started = False
        report = {
            "drained": drained,
            "tenants": len(self._adapters),
            "consolidation": consolidation,
        }
        self.log(f"[tenant] 已停止：{report}")
        return report

    def _shutdown_tenants(self, timeout: float) -> str:
        """逐个租户跑会话结束钩子，**总时限** `timeout` 秒。"""
        with self._lock:
            adapters = list(self._adapters.items())
        if not adapters:
            return "没有租户需要收尾"

        deadline = time.time() + max(1.0, timeout)
        done = 0
        for name, adapter in adapters:
            remaining = deadline - time.time()
            if remaining <= 0:
                self.log(
                    f"[tenant] ⚠️ 巩固总时限用完，剩余 {len(adapters) - done} 个租户未收尾。"
                    "材料仍在各自 L0，不会丢。"
                )
                break
            holder: dict[str, Any] = {}

            def _run(a=adapter, h=holder) -> None:
                try:
                    h["results"] = a.shutdown()
                except Exception as exc:  # noqa: BLE001
                    h["error"] = f"{type(exc).__name__}: {exc}"

            thread = threading.Thread(target=_run, name=f"scml-shutdown-{name}", daemon=True)
            thread.start()
            thread.join(remaining)
            if thread.is_alive():
                self.log(f"[tenant] ⚠️ 租户 {name} 巩固超时，先继续停止")
                break
            if "error" in holder:
                self.log(f"[tenant] ⚠️ 租户 {name} 收尾出错：{holder['error']}")
            else:
                done += 1
        return f"{done}/{len(adapters)} 个租户已收尾"

    # ------------------------------------------------------------ 路由

    def handle(self, incoming: Any) -> Any:
        chat_id = str(getattr(incoming, "chat_id", "") or "")
        if not chat_id:
            return None
        adapter = self._adapter_for(chat_id)
        # 主动消息的排期基准 = 用户最后一句（开关关着时这里几乎零开销：
        # loop 内部先看缓存的总开关，关着直接返回）。
        try:
            from scheduler.loop import get_loop

            get_loop().note_user_message(chat_id, str(getattr(incoming, "text", "") or ""),
                                         owner_id=self._owner_id(chat_id))
        except Exception as exc:  # noqa: BLE001 —— 排期坏了不能影响回复
            self.log(f"[proactive] 钩子异常（不影响回复）：{type(exc).__name__}: {exc}")
        return adapter.handle_message(incoming)

    def _owner_id(self, chat_id: str) -> str:
        """把 chat_id 换成 U012 这种序号（主动配置按用户覆盖时要用）。"""
        registry = self._registry()
        row = registry.get(chat_id) if registry is not None else None
        if not row:
            return ""
        try:
            return f"U{int(row.get('user_no')):03d}"
        except (TypeError, ValueError):
            return ""

    def notify_interjection(self, incoming: Any) -> None:
        """生成中新消息：立即让适配器接住（不等当前回答结束）。"""
        chat_id = str(getattr(incoming, "chat_id", "") or "")
        if not chat_id:
            return
        try:
            adapter = self._adapter_for(chat_id)
            adapter.notify_interjection(incoming)
        except Exception as exc:  # noqa: BLE001
            self.log(f"[tenant] 插话通知失败（不影响主路）：{type(exc).__name__}: {exc}")

    def _adapter_for(self, chat_id: str) -> MindAdapter:
        name = self._tenant_for(chat_id)
        self._ensure_user(chat_id)
        with self._lock:
            adapter = self._adapters.get(name)
            if adapter is not None:
                return adapter
            adapter = self._build_adapter(name, chat_id=chat_id)
            self._adapters[name] = adapter
            return adapter

    # ------------------------------------------------------------ 用户登记表
    #
    # 2026-10-27：给每个 chat 分配人读序号（U001…），并存"按用户覆盖"的设置
    # （人格 / 本人补充要求）。登记表是**全局运维库** data/admin.db，
    # 记忆和话题线仍在各自租户库里 —— 那里本来就按用户隔离。

    def _registry(self):
        try:
            from store.user_registry import UserRegistry

            if not hasattr(self, "_users_registry"):
                self._users_registry = UserRegistry()
            return self._users_registry
        except Exception:  # noqa: BLE001 —— 登记表坏了不能影响聊天
            return None

    def _ensure_user(self, chat_id: str) -> None:
        try:
            registry = self._registry()
            if registry is not None:
                registry.ensure(chat_id)
        except Exception as exc:  # noqa: BLE001
            self.log(f"[user] 登记失败（不影响聊天）：{type(exc).__name__}: {exc}")

    def _user_settings(self, chat_id: str) -> tuple[str | None, str]:
        """这个用户的（人格覆盖, 补充要求）。读不出来就退回全局默认。"""
        try:
            registry = self._registry()
            row = registry.get(chat_id) if registry is not None else None
        except Exception:  # noqa: BLE001
            row = None
        if not row:
            return None, ""
        persona = str(row.get("persona") or "").strip() or None
        return persona, str(row.get("extra_prompt") or "")

    def _tenant_for(self, chat_id: str) -> str:
        """优先看别名（整个 chat_id 或裸 openid），否则自动生成。"""
        if chat_id in self.aliases:
            return safe_tenant_name(self.aliases[chat_id])
        _, _, target = str(chat_id or "").partition(":")
        if target and target in self.aliases:
            return safe_tenant_name(self.aliases[target])
        return tenant_name(chat_id)

    def _build_adapter(self, name: str, *, chat_id: str = "") -> MindAdapter:
        directory = self.data_root / name
        directory.mkdir(parents=True, exist_ok=True)
        db_path = directory / "store.db"
        message_store = None
        if self.message_model_enabled:
            # 话题线/消息模型也按租户分库 —— 否则不同测试人员的话题会混在一起
            # （它们按 chat_id 隔离，但库是共享的；分库更彻底）。
            from memory.message_model import build_message_store

            message_store = build_message_store(db_path)

        # ★ 按用户覆盖（2026-10-27）：人格 / 本人补充要求
        user_persona, user_extra = self._user_settings(chat_id) if chat_id else (None, "")

        mind = build_mind(
            str(db_path), llm_client=self.llm, embedder=self.embedder,
            shared_condensed_store=self.shared_condensed_store,
            seed_base_rules=True,
            persona=user_persona,
            extra_prompt=user_extra,
            # ★ 同一个实例交给两边（2026-10-25）：记忆层要摊开工作集，
            #   宿主适配器要继续写消息/建线。各建一个"碰巧指向同一个库文件"
            #   是隐式耦合 —— 那种接线出问题时不会报错。
            message_store=message_store,
        )

        adapter = MindAdapter(
            mind, self.platform, log=self.log, message_store=message_store,
            message_model_enabled=self.message_model_enabled,
            session_state_path=directory / "service" / "sessions.json",
            share_buffer_enabled=bool(config.SHARE_BUFFER_ENABLED),
            has_pending=self.dispatcher.has_pending,
        )
        self.log(f"[tenant] 新租户：{name} → {db_path}")
        return adapter

    # ------------------------------------------------------------ 观测/通知

    def announce(self, text: str) -> None:
        for chat_id in self.known_chats():
            try:
                self.platform.send_text(chat_id, text)
            except Exception as exc:  # noqa: BLE001
                self.log(f"[tenant] 通知 {chat_id} 失败：{type(exc).__name__}: {exc}")

    def known_chats(self) -> list[str]:
        with self._lock:
            adapters = list(self._adapters.values())
        chats: list[str] = []
        for adapter in adapters:
            chats.extend(adapter.sessions.known_chats())
        return sorted(set(chats))

    def stats(self) -> dict[str, Any]:
        data = self.dispatcher.stats()
        with self._lock:
            names = sorted(self._adapters)
        data["tenants"] = names
        data["tenant_count"] = len(names)
        data["known_chats"] = self.known_chats()
        return data
