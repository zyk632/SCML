"""运行时：把「记忆层 / 平台 / 适配器 / 调度器」装成一个可启动、可停止的对象。

## 分层

```
QQBotPlatform（收发）
      ↓ 投递
ChatDispatcher（按会话串行 + 跨会话并发）
      ↓ 调
MindAdapter（会话历史、人格、错误兜底）
      ↓ 调
ScmlMind（记忆机制）
```

## 停止顺序（**不能反**）

```
① platform.stop()      先不再收新消息，且把它自己的收件箱排空
② dispatcher.close()   等已经在处理的回答跑完（最多 drain_timeout 秒）
③ adapter.shutdown()   对每个会话跑巩固（最多 consolidate_timeout 秒）
```

第 ③ 步是**已知的同步慢操作**（要调 LLM，几秒到几十秒/会话）。
停机更新时给它一个总时限：超时就**如实记日志**并继续停 ——
材料仍在 L0，不会丢，只是这次没巩固（下次会话结束还会再处理）。
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Callable

import config
from im_adapter import MindAdapter
from memory.scml_mind import build_mind
from service.dispatch import ChatDispatcher
from service.scheduler import IdleConsolidator


class BotRuntime:
    """个人版运行时：一个进程、一个用户、一个库，服务这个用户的多个会话。

    说明：`TenantRouter` 是多人版的按会话分库路由；这条单库路径原本是早期版本，
    没接消息模型（话题线）。个人版默认走这里，所以这里也把 message_store 接上
    （与 `TenantRouter._build_adapter` 同一套接线），否则个人版会少掉会话内逻辑链。
    """

    def __init__(
        self,
        *,
        platform: Any,
        db_path: str | Path,
        llm: Any,
        embedder: Any,
        log: Callable[[str], None] = print,
        workers: int = 4,
        max_pending_per_chat: int = 20,
        message_model_enabled: bool | None = None,
    ) -> None:
        self.platform = platform
        self.log = log
        enabled = (
            bool(config.MESSAGE_MODEL_ENABLED)
            if message_model_enabled is None
            else bool(message_model_enabled)
        )
        self.message_model_enabled = enabled

        message_store = None
        if enabled:
            from memory.message_model import build_message_store

            message_store = build_message_store(str(db_path))

        self.mind = build_mind(
            str(db_path),
            llm_client=llm,
            embedder=embedder,
            seed_base_rules=True,
            message_store=message_store,
        )

        # dispatcher 的 handler/interrupt 通过闭包取 self.adapter；
        # 不会在构造期间被调用（只有 start 之后、平台收到消息才进 submit）。
        self.adapter = None
        self.dispatcher = ChatDispatcher(
            lambda incoming: self.adapter.handle_message(incoming),
            workers=workers,
            max_pending_per_chat=max_pending_per_chat,
            log=log,
            interrupt_callback=lambda incoming: self.adapter.notify_interjection(incoming),
        )
        session_dir = Path(db_path).parent / "service"
        self.adapter = MindAdapter(
            self.mind,
            platform,
            log=log,
            message_store=message_store,
            message_model_enabled=enabled,
            session_state_path=session_dir / "sessions.json",
            share_buffer_enabled=bool(config.SHARE_BUFFER_ENABLED),
            has_pending=self.dispatcher.has_pending,
        )
        self.scheduler: IdleConsolidator | None = None
        if config.CONSOLIDATE_IDLE_ENABLED:
            self.scheduler = IdleConsolidator(
                lambda: [self.adapter],
                interval_s=config.CONSOLIDATE_SCAN_INTERVAL_S,
                idle_s=config.CONSOLIDATE_IDLE_MINUTES * 60.0,
                log=log,
            )
        self._started = False

    # ------------------------------------------------------------ 生命周期

    def start(self) -> None:
        """启动平台。平台会把每条消息交给 `dispatcher.submit`（只入队，很快）。"""
        self.platform.start(self.dispatcher.submit)
        if self.scheduler is not None:
            self.scheduler.start()
        self._started = True
        self.log(
            f"[service] 已启动：{self.dispatcher.stats()['workers']} 个会话工作线程"
        )

    def stop(
        self,
        *,
        drain_timeout: float = 15.0,
        consolidate_timeout: float = 45.0,
        announce: str = "",
    ) -> dict[str, Any]:
        """优雅停止。返回一份可打印的收尾报告。"""
        if announce:
            self.announce(announce)

        report: dict[str, Any] = {"drained": False, "consolidation": "未执行"}
        if self.scheduler is not None:
            self.scheduler.stop()
        if self._started:
            self.platform.stop()
        report["drained"] = self.dispatcher.close(timeout=drain_timeout)
        report["consolidation"] = self._shutdown_adapter(consolidate_timeout)
        self._started = False
        self.log(f"[service] 已停止：{report}")
        return report

    def _shutdown_adapter(self, timeout: float) -> str:
        """在**限时线程**里跑会话结束钩子（巩固）。

        为什么要限时：`on_session_end` 是同步调 LLM 的（docstring 里已承认）。
        3~4 个会话串行跑可能超过一分钟，而停机更新不该等那么久。
        """
        holder: dict[str, Any] = {}

        def _run() -> None:
            try:
                holder["results"] = self.adapter.shutdown()
            except Exception as exc:  # noqa: BLE001
                holder["error"] = f"{type(exc).__name__}: {exc}"

        thread = threading.Thread(target=_run, name="scml-shutdown", daemon=True)
        thread.start()
        thread.join(timeout)
        if thread.is_alive():
            self.log(
                f"[service] ⚠️ 巩固超过 {timeout:.0f} 秒仍在跑，先继续停止。"
                "材料还在 L0，不会丢；下次会话结束会再处理。"
            )
            return "超时，未等完（材料仍在 L0）"
        if "error" in holder:
            return f"出错：{holder['error']}"
        results = holder.get("results") or []
        return f"{len(results)} 个会话已收尾"

    # ------------------------------------------------------------ 观测/通知

    def announce(self, text: str) -> None:
        """给本次运行中见过的会话发一句通知（比如停机更新）。

        ⚠️ 不带 `msg_id` = **主动消息**，受频控/用户开关限制。
        失败只记日志，不阻断停机。
        """
        for chat_id in self.adapter.sessions.known_chats():
            try:
                self.platform.send_text(chat_id, text)
            except Exception as exc:  # noqa: BLE001
                self.log(f"[service] 通知 {chat_id} 失败：{type(exc).__name__}: {exc}")

    def stats(self) -> dict[str, Any]:
        data = self.dispatcher.stats()
        data["known_chats"] = sorted(self.adapter.sessions.known_chats())
        return data
