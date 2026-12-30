"""定时巩固（T2.8）：长期挂着的服务也要长 L2。

## 为什么需要

`MindAdapter.on_session_end()` 原来只在**停服务**时调用。
但测试人员的用法是"服务一直开着"——会话永远不结束，未巩固材料就永远留在 L0，
**L2 永远不会长出来**。

所以加一个后台线程：每隔 `CONSOLIDATE_SCAN_INTERVAL_S` 秒扫一遍，
把**空闲超过 `CONSOLIDATE_IDLE_MINUTES`** 的会话交给 `consolidate_idle()`。

## 为什么不是"定时把所有会话都巩固一遍"

- 正在聊天的人会被打断（虽然 `consolidate_idle` 有 per-chat 锁，但没必要）；
- 短时间反复巩固同一段材料是白花钱；
- 空闲阈值让"这一段说完了"有明确语义。

## 线程安全

- 只读 `adapter.sessions.known_chats()`，真正的锁在 `MindAdapter.consolidate_idle()` 里；
- 调度线程出错只记日志，**不能把整个服务带崩**。
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable


class IdleConsolidator:
    """后台定时扫空闲会话。"""

    def __init__(
        self,
        adapters: Callable[[], list[Any]] | list[Any],
        *,
        interval_s: float = 60.0,
        idle_s: float = 30 * 60.0,
        log: Callable[[str], None] = print,
    ) -> None:
        if callable(adapters):
            self._adapters = adapters
        else:
            # 允许直接传一个 adapter，也允许传 list
            items = adapters if isinstance(adapters, (list, tuple)) else [adapters]
            self._adapters = lambda: list(items)
        self.interval_s = max(1.0, float(interval_s))
        self.idle_s = max(1.0, float(idle_s))
        self.log = log
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="scml-consolidate", daemon=True
        )
        self._thread.start()
        self.log(
            f"[consolidate] 定时巩固已启动：每 {self.interval_s:.0f} 秒扫一次，"
            f"空闲 {self.idle_s / 60:.0f} 分钟就巩固"
        )

    def stop(self, *, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    def tick(self) -> list[dict[str, Any]]:
        """扫一次（测试可直接调）。返回本轮所有巩固结果。"""
        all_results: list[dict[str, Any]] = []
        try:
            adapters = list(self._adapters())
        except Exception as exc:  # noqa: BLE001
            self.log(f"[consolidate] 取 adapter 失败：{type(exc).__name__}: {exc}")
            return all_results

        for adapter in adapters:
            consolidate = getattr(adapter, "consolidate_idle", None)
            if consolidate is None:
                continue
            try:
                results = consolidate(max_idle_s=self.idle_s)
            except Exception as exc:  # noqa: BLE001
                self.log(
                    f"[consolidate] 扫描出错：{type(exc).__name__}: {exc}"
                )
                continue
            if results:
                all_results.extend(results)
                self.log(f"[consolidate] 本轮巩固了 {len(results)} 个空闲会话")
        return all_results

    def _loop(self) -> None:
        while not self._stop.is_set():
            started = time.time()
            self.tick()
            elapsed = time.time() - started
            # 用 wait 而不是 sleep：stop() 能立刻打断
            self._stop.wait(max(0.1, self.interval_s - elapsed))
