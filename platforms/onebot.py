"""QQ 平台的接入（**OneBot 11 协议**）。

## 为什么是 OneBot 11

QQ 机器人没有官方开放接口（个人号），生态里的事实标准是 **OneBot 11**
（原 CQHTTP）。它是**文本协议**（JSON），所以：

- **不需要拉别人的项目** —— 自己实现客户端只要几百行
- **不引入别人的抽象层** —— 直接实现我们的 `Platform` Protocol
- 服务端（NapCat / Lagrange）由用户自己跑，我们只做协议对接

## ⚠️ 风险（必须写在这里，不能只写在文档里）

- **用小号**。腾讯对"非官方客户端"一直有风控，**可能封号**。
- **不要用主号**、不要在号上有重要数据。
- 这是**测试用途**，不是生产部署。

## 协议的两条腿（为什么要混合）

| 方向 | 用什么 | 为什么 |
|---|---|---|
| **收消息** | 正向 WebSocket | HTTP 上报需要我们自己起一个服务（还要端口/公网）；WS 是我们连出去 |
| **发消息** | HTTP POST | `Platform.send_text` 是**同步**接口，HTTP 天生同步，不用桥接 |

⚠️ 所以 NapCat/Lagrange 那边要**同时开两个**：
- HTTP 服务端：`http://127.0.0.1:3000`（发消息）
- 正向 WebSocket：`ws://127.0.0.1:3001`（收事件）

## 线程模型

```
WS 线程（asyncio）  ──收到事件──▶  队列  ──▶  工作线程（同步）──▶ MindAdapter
                                                   │
                                                   └──▶ HTTP 发送
```

**为什么必须过队列**：`MindAdapter.handle_message` 会调 LLM（几秒到几十秒）。
直接在 WS 的 asyncio 循环里调它，**整条连接会被卡死**（收不到新消息、心跳超时）。

## 消息格式（OneBot 11 的两种）

- `post_type == "message"` + `message_type == "private"` → 私聊
- `post_type == "message"` + `message_type == "group"` → 群聊
- 其它（`notice` / `request` / `meta_event`）→ **忽略**（测试阶段不需要）

`chat_id` 的编码：`"private:<user_id>"` / `"group:<group_id>"`
—— 这样私聊和群聊不会撞车（同一个号既可能私聊又可能在群里）。
"""

from __future__ import annotations

import asyncio
import json
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

# OneBot 11 的 action 名
ACTION_SEND_PRIVATE = "send_private_msg"
ACTION_SEND_GROUP = "send_group_msg"

# chat_id 前缀
CHAT_PRIVATE = "private:"
CHAT_GROUP = "group:"


@dataclass
class OneBotIncoming:
    """一条入站消息（**字段和 `dbot/feishu.py` 的 on_message 一致**）。

    为什么保持一致：`MindAdapter.handle_message` 是按那几个字段写的，
    多一层转换只会多一个出错的地方。
    """

    text: str
    chat_id: str
    message_id: str
    is_card_action: bool = False
    raw: dict[str, Any] = field(default_factory=dict)


def parse_event(event: dict[str, Any]) -> OneBotIncoming | None:
    """把 OneBot 事件转成 `OneBotIncoming`；**不是消息事件就返回 None**。

    单独抽成纯函数，是为了能**离线测**（不用起真的 WS/Q）。
    """
    if not isinstance(event, dict):
        return None
    if event.get("post_type") != "message":
        return None
    message_type = event.get("message_type")
    raw_text = str(event.get("raw_message") or "").strip()
    if not raw_text:
        return None

    if message_type == "private":
        user_id = event.get("user_id")
        if user_id is None:
            return None
        chat_id = f"{CHAT_PRIVATE}{user_id}"
        message_id = str(event.get("message_id") or "")
    elif message_type == "group":
        group_id = event.get("group_id")
        user_id = event.get("user_id")
        if group_id is None:
            return None
        # ⚠️ 群聊的 chat_id 带上"谁说的" —— 单人测试用不到，
        #    但群聊时同一句话来自不同人，语义完全不同（说话人本身就是信息）。
        chat_id = f"{CHAT_GROUP}{group_id}"
        message_id = str(event.get("message_id") or "")
    else:
        return None

    return OneBotIncoming(
        text=raw_text,
        chat_id=chat_id,
        message_id=message_id,
        is_card_action=False,
        raw=event,
    )


def split_chat_id(chat_id: str) -> tuple[str, str]:
    """`"private:123"` → `("private", "123")`。坏的输入返回 `("private", 原样)`。"""
    text = str(chat_id or "")
    if text.startswith(CHAT_GROUP):
        return "group", text[len(CHAT_GROUP):]
    if text.startswith(CHAT_PRIVATE):
        return "private", text[len(CHAT_PRIVATE):]
    return "private", text


class OneBotPlatform:
    """实现 `Platform` Protocol：`send_text` + `update_card`。

    ## 怎么用

        platform = OneBotPlatform(http_url="http://127.0.0.1:3000",
                                  ws_url="ws://127.0.0.1:3001")
        adapter = MindAdapter(mind, platform)
        platform.start(adapter.handle_message)     # 开始收消息（后台线程）
        ...
        platform.stop()
    """

    name = "onebot-qq"

    # ★ 支持 CQ 码（所以 `im_adapter` 会把 `[表情:xxx]` 展开成 `[CQ:image,...]`）。
    #   飞书那边没有这个标志，所以它的表情标记不会被展开。
    supports_cq_code = True

    def __init__(
        self,
        *,
        http_url: str = "http://127.0.0.1:3000",
        ws_url: str = "ws://127.0.0.1:3001",
        access_token: str = "",
        log: Callable[[str], None] = print,
        reconnect_seconds: float = 3.0,
        queue_size: int = 100,
    ) -> None:
        self.http_url = http_url.rstrip("/")
        self.ws_url = ws_url
        self.access_token = access_token or ""
        self.log = log
        self.reconnect_seconds = reconnect_seconds

        self._inbox: queue.Queue[OneBotIncoming] = queue.Queue(maxsize=queue_size)
        self._ws_thread: threading.Thread | None = None
        self._worker: threading.Thread | None = None
        self._stop = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._on_message: Callable[[Any], Any] | None = None

    # ---------------------------------------------------------------- 启动/停止
    def start(self, on_message: Callable[[Any], Any]) -> None:
        """开始收消息。`on_message` 就是 `adapter.handle_message`。"""
        if self._ws_thread is not None:
            return
        self._on_message = on_message
        self._stop.clear()

        self._worker = threading.Thread(
            target=self._work_loop, name="onebot-worker", daemon=True
        )
        self._worker.start()

        self._ws_thread = threading.Thread(
            target=self._ws_loop, name="onebot-ws", daemon=True
        )
        self._ws_thread.start()
        self.log(f"[onebot] 已启动：收 {self.ws_url}｜发 {self.http_url}")

    def stop(self, *, timeout: float = 5.0, drain: bool = True) -> None:
        """停止。

        ## 关闭顺序很重要（踩过）

        `
        ① 先停 WS（不再收新消息）
        ② 再等队列清空（正在处理的那些跑完）
        ③ 最后停工作线程
        `

        ⚠️ 第一版是"直接 _stop.set() 然后 join" —— 结果**队列里剩下的消息全丢了**。
        测试里 3 条只处理了 1 条才发现（erify_onebot.py 第 4 节）。

        但 drain 也有代价：如果 WS 还在猛收，队列可能一直不空。
        所以这里先关 WS，且 drain 最多等 	imeout 秒。
        """
        # ① 先停 WS 线程，让队列不再增长
        if self._ws_thread is not None:
            self._ws_thread.join(timeout=timeout)
            self._ws_thread = None

        # ② 再等队列清空 —— **必须在 _stop.set() 之前**！
        #
        # ⚠️ 第一版把 _stop.set() 放在最前面，工作线程的 while not _stop.is_set()
        #    立刻退出，drain 根本没意义（测试里 3 条只处理了 1 条）。
        if drain and self._worker is not None:
            deadline = time.time() + timeout
            while not self._inbox.empty() and time.time() < deadline:
                time.sleep(0.05)

        # ③ 最后才设停止标志 + 停工作线程
        self._stop.set()
        if self._worker is not None:
            self._worker.join(timeout=timeout)
            self._worker = None
        self.log("[onebot] 已停止")

    # ---------------------------------------------------------------- 收（WS）
    def _ws_loop(self) -> None:
        """在独立线程里跑 asyncio，断线自动重连。"""
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._connect_forever())
        finally:
            self._loop.close()

    async def _connect_forever(self) -> None:
        import websockets

        while not self._stop.is_set():
            try:
                headers = {}
                if self.access_token:
                    headers["Authorization"] = f"Bearer {self.access_token}"
                async with websockets.connect(
                    self.ws_url, additional_headers=headers,
                    ping_interval=20, ping_timeout=20, max_size=2**22,
                ) as socket:
                    self.log(f"[onebot] WebSocket 已连接：{self.ws_url}")
                    async for raw in socket:
                        if self._stop.is_set():
                            break
                        try:
                            event = json.loads(raw)
                        except (json.JSONDecodeError, TypeError):
                            continue
                        incoming = parse_event(event)
                        if incoming is None:
                            continue
                        try:
                            self._inbox.put_nowait(incoming)
                        except queue.Full:
                            # 队列满 = 处理不过来。**丢掉并告警**，不许静默。
                            self.log("[onebot] ⚠️ 收件箱满了，丢弃一条消息")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                if self._stop.is_set():
                    break
                self.log(
                    f"[onebot] 连接断开（{type(exc).__name__}: {exc}），"
                    f"{self.reconnect_seconds:.0f} 秒后重连"
                )
                await asyncio.sleep(self.reconnect_seconds)

    # ---------------------------------------------------------------- 处理（工作线程）
    def _work_loop(self) -> None:
        """同步处理队列。**这里调 LLM，所以绝不能在 WS 的 asyncio 循环里跑。**"""
        while not self._stop.is_set():
            try:
                incoming = self._inbox.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                if self._on_message is not None:
                    self._on_message(incoming)
            except Exception as exc:  # noqa: BLE001
                # 一条消息出错不能毁掉整条管线，但**必须留痕**
                self.log(f"[onebot] 处理消息出错：{type(exc).__name__}: {exc}")

    # ---------------------------------------------------------------- 发（HTTP，同步）
    def send_text(self, chat_id: str, text: str, reply_to: str = "") -> str | None:
        """发一条文本。返回平台消息 id（拿不到就 None）。

        ⚠️ **失败不抛异常**：`MindAdapter` 的容错原则是"用户必须收到点什么"，
        这里抛出去会让整轮失败。所以失败时记日志、返回 None。
        """
        kind, target = split_chat_id(chat_id)
        action = ACTION_SEND_GROUP if kind == "group" else ACTION_SEND_PRIVATE
        key = "group_id" if kind == "group" else "user_id"
        try:
            number = int(target)
        except (TypeError, ValueError):
            self.log(f"[onebot] 坏的 chat_id：{chat_id!r}")
            return None

        payload = {"action": action, "params": {key: number, "message": text}}
        try:
            import httpx

            response = httpx.post(
                f"{self.http_url}/", json=payload, timeout=15.0,
                headers=(
                    {"Authorization": f"Bearer {self.access_token}"}
                    if self.access_token else None
                ),
            )
            data = response.json()
        except Exception as exc:  # noqa: BLE001
            self.log(f"[onebot] 发送失败：{type(exc).__name__}: {exc}")
            return None

        if not isinstance(data, dict) or data.get("status") not in (None, "ok"):
            self.log(f"[onebot] 发送被拒：{data}")
            return None
        result = data.get("data")
        if isinstance(result, dict) and result.get("message_id") is not None:
            return str(result["message_id"])
        return None

    def update_card(self, chat_id: str, card: dict, reply_to: str = "") -> str | None:
        """QQ 没有"卡片"这个概念 —— **如实返回 None，不假装支持**。

        项目原则：不许把"没实现"伪装成"实现了但没效果"。
        """
        self.log("[onebot] update_card 未实现（QQ 没有卡片消息）")
        return None
