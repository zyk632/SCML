"""打包层（宿主的运行时）。

这个包回答两个问题：

1. **服务怎么跑**：`runtime.BotRuntime` 把 Mind、平台、适配器、调度器装在一起，
   并提供 `start()` / `stop()` / `stats()`。
2. **多人并发怎么办**：`dispatch.ChatDispatcher` 保证**同一个会话串行**
   （否则同一窗口的消息会乱序、历史会交错），同时**不同会话并发**
   （否则一个慢回答把所有人卡住）。

`status.py` 负责日志落盘和服务状态文件（给 `tools/service_ctl.py` 看）。

⚠️ 这里刻意**不碰记忆机制**：只编排，不重新实现检索/巩固。
"""

from __future__ import annotations
