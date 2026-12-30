"""按会话串行、跨会话并发的调度器。

## 为什么需要它（不是"多开几个线程"就完了）

平台层的 worker 只有一个（`QQBotPlatform._work_loop`），它原来是**直接**调
`MindAdapter.handle_message` 的。于是一轮回答要等 LLM（几秒到几十秒）时：

```
用户 A 发一句 ──▶ 等 8 秒
用户 B 发一句 ──▶ 再等 8 秒   ← 明明和 A 无关，却被 A 堵住
用户 C 发一句 ──▶ 再等 8 秒
```

3~4 个测试人员同时说话时，最后一个人要等几十秒。**这不是模型慢，是排队排的。**

## 但也不能简单地"多开几个线程"

同一个会话的两条消息**必须串行**，而且**顺序不能乱**：

- `MindAdapter` 里虽然有 per-chat 锁，但它是"谁先抢到谁先跑" ——
  两个 worker 同时拿到同一 chat 的 A1、A2，锁只能保证不并发，
  **不能保证 A1 先跑**。回复顺序可能颠倒。
- 历史（`SessionState.history`）也会交错。

## 所以这里的规则

```
submit(msg)
  → 按 chat_id 放进该会话自己的待办队列（FIFO）
  → 如果这个会话**没有**在跑：立刻交给线程池
  → 如果有：只排队，等当前这条跑完再由 _run 的 finally 取下一条
```

结果：

| 场景 | 行为 |
|---|---|
| 同一会话连发 3 条 | 严格按 1 → 2 → 3 处理 |
| 4 个会话各发 1 条 | 最多 4 个并发（受 `workers` 限制） |
| 某个会话已经堆了 N 条 | 超过 `max_pending_per_chat` 就**丢弃并留痕**（不静默） |

⚠️ 丢弃是最后手段，不是常态：真实聊天里一个人连发 20 条已经不正常了。
真要更宽松，把 `max_pending_per_chat` 调大即可。
"""

from __future__ import annotations

import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable


def _chat_muted(chat_id: str) -> bool:
    """这个会话是否被单独停服。**永不抛异常**（运维状态读不出来不能影响主路）。"""
    try:
        from service.mute import is_muted

        return bool(is_muted(chat_id))
    except Exception:  # noqa: BLE001
        return False


class ChatDispatcher:
    """把"平台投递的消息"分发给线程池，同时保证**每个会话内部串行**。"""

    def __init__(
        self,
        handler: Callable[[Any], Any],
        *,
        workers: int = 4,
        max_pending_per_chat: int = 20,
        log: Callable[[str], None] = print,
        interrupt_callback: Callable[[Any], None] | None = None,
    ) -> None:
        if workers < 1:
            raise ValueError(f"workers 至少 1，收到 {workers}")
        self._handler = handler
        self._workers = int(workers)
        self._max_pending = max(1, int(max_pending_per_chat))
        self._log = log
        self._interrupt_callback = interrupt_callback

        self._lock = threading.Lock()
        self._idle = threading.Event()
        self._idle.set()
        self._executor = ThreadPoolExecutor(
            max_workers=self._workers, thread_name_prefix="scml-chat"
        )

        # chat_id -> 待处理消息（FIFO）
        self._pending: dict[str, deque[Any]] = {}
        # 正在跑的 chat_id（保证同会话只有一个在跑）
        self._active: set[str] = set()

        self._submitted = 0
        self._handled = 0
        self._dropped = 0
        self._inflight = 0
        self._closed = False
        self._started_at = time.time()

    # ------------------------------------------------------------ 投递

    def submit(self, incoming: Any) -> bool:
        """投递一条消息。返回 False 表示被拒（已关闭 / 队列满）。

        ⚠️ 这个方法**必须快**：平台层的 worker 会同步调它。
        它只做入队 + 可能的一次 `executor.submit`，绝不调 LLM。
        """
        chat_id = str(getattr(incoming, "chat_id", "") or "")
        if not chat_id:
            self._log("[dispatch] ⚠️ 收到没有 chat_id 的消息，丢弃")
            return False

        with self._lock:
            if self._closed:
                self._log("[dispatch] 服务正在停止，拒绝新消息")
                return False
            # ★ 单会话停服（2026-10-27）：只停这一个 chat，别人照常。
            if _chat_muted(chat_id):
                self._dropped += 1
                self._log(f"[mute] 会话 {chat_id} 已被停服，丢弃一条消息")
                return False
            was_active = chat_id in self._active
            queue = self._pending.get(chat_id)
            if queue is None:
                queue = deque()
                self._pending[chat_id] = queue
            if len(queue) >= self._max_pending:
                self._dropped += 1
                self._log(
                    f"[dispatch] ⚠️ 会话 {chat_id} 待办已满"
                    f"（{self._max_pending} 条），丢弃一条"
                )
                return False
            queue.append(incoming)
            self._submitted += 1
            self._start_next_locked(chat_id)
        # 如果在生成中又来了一条：先让适配器立即接住用户，别等整段回答结束。
        if was_active and self._interrupt_callback is not None:
            try:
                self._interrupt_callback(incoming)
            except Exception as exc:  # noqa: BLE001
                self._log(
                    f"[dispatch] 插话回调失败（不影响主路）："
                    f"{type(exc).__name__}: {exc}"
                )
        return True

    # ------------------------------------------------------------ 内部调度

    def has_pending(self, chat_id: str) -> bool:
        """这个会话是否还有在途/待办消息（分享缓冲的“载波侦听”）。"""
        with self._lock:
            return chat_id in self._active or bool(self._pending.get(chat_id))

    def _start_next_locked(self, chat_id: str) -> None:
        """调用方**必须已持有 `_lock`**。"""
        if chat_id in self._active:
            return
        queue = self._pending.get(chat_id)
        if not queue:
            self._pending.pop(chat_id, None)
            return

        item = queue.popleft()
        if not queue:
            self._pending.pop(chat_id, None)
        self._active.add(chat_id)
        self._inflight += 1
        self._idle.clear()
        self._executor.submit(self._run, chat_id, item)

    def _run(self, chat_id: str, incoming: Any) -> None:
        try:
            self._handler(incoming)
        except Exception as exc:  # noqa: BLE001
            # 一条消息出错不能毁掉整个服务，但必须留痕。
            self._log(f"[dispatch] 处理消息出错（{chat_id}）：{type(exc).__name__}: {exc}")
        finally:
            with self._lock:
                self._inflight -= 1
                self._handled += 1
                self._active.discard(chat_id)
                self._start_next_locked(chat_id)
                # 空闲信号：**不管有没有 close**，只要没有在途、没有待办就算空闲。
                # （早先只在 `_closed` 时置位，导致 `wait_idle()` 永远等不到。）
                if self._inflight == 0 and not self._pending:
                    self._idle.set()

    # ------------------------------------------------------------ 关闭

    def close(self, *, timeout: float = 15.0) -> bool:
        """停止接收新消息，等已在处理的跑完。返回是否在超时前排空。"""
        with self._lock:
            self._closed = True
            if self._inflight == 0 and not self._pending:
                self._idle.set()

        drained = self._idle.wait(timeout)
        if not drained:
            self._log(
                f"[dispatch] ⚠️ 排空超时（{timeout:.0f} 秒）："
                f"仍在处理 {self._inflight} 条，待办 {sum(len(q) for q in self._pending.values())} 条"
            )
        # `wait=True` 会卡住退出；任务本身会跑完，进程退出时线程池会被回收。
        self._executor.shutdown(wait=False)
        return drained

    def wait_idle(self, *, timeout: float = 15.0) -> bool:
        """等当前所有消息处理完（不关闭，用于测试与状态检查）。"""
        return self._idle.wait(timeout)

    # ------------------------------------------------------------ 观测

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "workers": self._workers,
                "submitted": self._submitted,
                "handled": self._handled,
                "dropped": self._dropped,
                "inflight": self._inflight,
                "active_chats": len(self._active),
                "pending_messages": sum(len(q) for q in self._pending.values()),
                "pending_chats": len(self._pending),
                "closed": self._closed,
                "uptime_s": round(time.time() - self._started_at, 1),
            }
