"""QQ 官方机器人平台（QQ 开放平台 API v2）。

## 为什么换掉 OneBot

旧方案（NapCat / Lagrange + OneBot 11）是**第三方协议**，实测有三个问题：

1. **版本绑死**：NapCat 要求 QQ `9.9.22`，用户的 QQ 是 `9.9.32` —— 注入后 QQ 进程
   立刻退出（`Process exited.`，已实测，不是猜）。
2. **有封号风险**：腾讯对非官方客户端一直有风控，只能拿小号试。
3. **协议端一升级就失效**：我们修的是对接层，坏的是别人的注入层。

官方开放平台（https://q.qq.com）给的是稳定接口：**AppID + AppSecret → access_token**，
OpenAPI 发消息、WebSocket 收事件，**不需要在本机跑 QQ 客户端**。

## 协议事实（2026-10-19 官方文档，逐条对过）

| 环节 | 做法 |
|---|---|
| 取 token | `POST /app/getAppAccessToken`，body `{appId, clientSecret}` |
| 鉴权头 | `Authorization: QQBot <access_token>` |
| 网关 | `GET /gateway` → `wss://api.bot.qq.com/websocket/` |
| 登录 | `op=2 Identify`，token 写成 `"QQBot <token>"`，intents = `1<<25` |
| 心跳 | `op=1`，`d` = 最新收到的 `s`；服务端回 `op=11` |
| 单聊收 | `C2C_MESSAGE_CREATE`，`author.user_openid` |
| 群聊收 | `GROUP_AT_MESSAGE_CREATE`，`group_openid`（content 已去掉 @ 前缀） |
| 发单聊 | `POST /v2/users/{user_openid}/messages` |
| 发群聊 | `POST /v2/groups/{group_openid}/messages` |
| 被动回复 | 带 `msg_id`（事件 `d.id`）+ `msg_seq`；单聊 60 分钟/4 次，群 5 分钟/5 次 |
| 图片 | 先 `POST /v2/.../files`（`file_data` 是 base64）拿 `file_info`，再 `msg_type=7` |

> ⚠️ `msg_seq` 是**同一个 `msg_id` 的回复序号**。相同 `msg_id + msg_seq` 重复发会失败，
> 所以一条用户消息要发几条（文字 + 表情），序号必须递增。

## 线程模型（和 OneBot 版一样，不能省）

```
WS 线程（asyncio） ──收到事件──▶ 队列 ──▶ 工作线程（同步）──▶ MindAdapter
                                             │
                                             └──▶ HTTP 发送
```

`MindAdapter.handle_message` 会调 LLM（几秒到几十秒）。直接在 WS 的 asyncio 循环里调它，
**整条连接会被卡死**（收不到新消息、心跳超时）—— 所以必须过队列。

## 安全

- `AppSecret` 只用于换 token，**不进日志、不进异常消息**。
- `access_token` 也不打印；日志只说 AppID。
"""

from __future__ import annotations

import asyncio
import base64
import json
import queue
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable

import config

# ---------------------------------------------------------------- 协议常量

DEFAULT_BASE_URL = "https://api.bot.qq.com"
DEFAULT_WS_URL = "wss://api.bot.qq.com/websocket/"

# `1 << 25` = GROUP_AND_C2C_EVENT：单聊消息 + 群里@机器人。
# 不要多开没权限的位 —— 网关会直接 4014 并关闭连接。
INTENTS_GROUP_AND_C2C = 1 << 25

EVENT_C2C = "C2C_MESSAGE_CREATE"
EVENT_GROUP_AT = "GROUP_AT_MESSAGE_CREATE"

CHAT_C2C = "c2c:"
CHAT_GROUP = "group:"

# 被动回复次数上限（官方文档「消息收发概述」）：单聊 4 次 / 群 5 次。
PASSIVE_REPLY_LIMIT = {"c2c": 4, "group": 5}

# 图片二进制直传的硬上限（官方文档：5M 以内；超过要走分片上传，本版没做）。
IMAGE_UPLOAD_MAX_BYTES = 5 * 1024 * 1024

# 去重窗口：同一条消息可能被平台重复推送（官方文档明确要求按 msg_id 去重）。
DEDUPE_TTL_S = 600.0
DEDUPE_MAX = 2000

# 网关关闭码（官方文档「WebSocket 错误码」）
_FATAL_CLOSE_CODES = {4001, 4002, 4010, 4011, 4012, 4013, 4014, 4914, 4915}
_REIDENTIFY_CLOSE_CODES = {4006, 4007}


class QQBotError(RuntimeError):
    """接口/协议错误。`code` 是平台返回的业务错误码（有就带上，便于查文档）。"""

    def __init__(self, message: str, code: Any = None) -> None:
        super().__init__(message)
        self.code = code


class _Reconnect(Exception):
    """内部信号：断线重连（不是错误，不打印堆栈）。"""

    def __init__(self, reason: str = "") -> None:
        super().__init__(reason)


class _GatewayFatal(Exception):
    """内部信号：网关明确拒绝（下架/封禁/无效 intents），不要重试。"""


# ---------------------------------------------------------------- 数据结构

@dataclass
class QQBotIncoming:
    """一条入站消息。

    字段和 `dbot/feishu.py` 的 `on_message` 一致 —— `MindAdapter` 是按那几个字段写的，
    多一层转换只会多一个出错的地方。
    """

    text: str
    chat_id: str
    message_id: str
    is_card_action: bool = False
    raw: dict[str, Any] = field(default_factory=dict)
    # 附件（图片/视频/语音/文件）。QQ 官方事件里是 `d.attachments`，
    # 每项至少含 `url` / `content_type` / `filename`。
    # 不解析它的话，机器人**看不到任何图片**，却可能嘴硬说"我能看"（实际发生过）。
    attachments: list[dict[str, Any]] = field(default_factory=list)


# ---------------------------------------------------------------- 纯函数（可离线测）

def parse_message_event(payload: dict[str, Any]) -> QQBotIncoming | None:
    """把一条网关 payload 转成 `QQBotIncoming`；**不是消息事件就返回 None**。

    只认两种事件：
    - `C2C_MESSAGE_CREATE`（单聊）
    - `GROUP_AT_MESSAGE_CREATE`（群里@机器人）

    其它（`READY` / `RESUMED` / 加好友 / 被拉群 …）一律返回 None ——
    测试阶段不需要，也不该假装处理了。
    """
    if not isinstance(payload, dict) or payload.get("op") != 0:
        return None
    event_type = payload.get("t")
    data = payload.get("d")
    if not isinstance(data, dict):
        return None

    author = data.get("author")
    author = author if isinstance(author, dict) else {}
    # 机器人自己的消息不能再触发一轮回答（否则两个 bot 会互相刷屏）。
    if author.get("bot"):
        return None

    if event_type == EVENT_C2C:
        openid = author.get("user_openid") or author.get("id")
        if not openid:
            return None
        chat_id = f"{CHAT_C2C}{openid}"
    elif event_type == EVENT_GROUP_AT:
        group_openid = data.get("group_openid")
        if not group_openid:
            return None
        chat_id = f"{CHAT_GROUP}{group_openid}"
    else:
        return None

    text = str(data.get("content") or "").strip()
    raw_attachments = data.get("attachments") or []
    attachments = [
        item for item in raw_attachments if isinstance(item, dict)
    ] if isinstance(raw_attachments, list) else []

    # ★ 纯图片/视频消息的 content 往往是空串。
    #   2026-10-20 真机事故：这里先 `if not text: return None`，
    #   把**只有附件的消息整个丢了** → 媒体层根本没机会看图，
    #   机器人却会说自己"看不见"（其实它连收都没收到）。
    #   所以：没有文字**但有附件**时要放行。
    if not text and not attachments:
        return None

    return QQBotIncoming(
        text=text,
        chat_id=chat_id,
        message_id=str(data.get("id") or ""),
        is_card_action=False,
        raw=payload,
        attachments=attachments,
    )


def split_chat_id(chat_id: str) -> tuple[str, str]:
    """`"c2c:abc"` → `("c2c", "abc")`；坏的输入返回 `("c2c", 原样)`。"""
    text = str(chat_id or "")
    if text.startswith(CHAT_GROUP):
        return "group", text[len(CHAT_GROUP):]
    if text.startswith(CHAT_C2C):
        return "c2c", text[len(CHAT_C2C):]
    return "c2c", text


def messages_path(kind: str, target: str) -> str:
    """发消息的路径。单聊和群聊是两套端点，不能拼错。"""
    if kind == "group":
        return f"/v2/groups/{target}/messages"
    return f"/v2/users/{target}/messages"


def files_path(kind: str, target: str) -> str:
    """上传富媒体的路径（单聊/群聊的上传结果**不互通**）。"""
    if kind == "group":
        return f"/v2/groups/{target}/files"
    return f"/v2/users/{target}/files"


def build_identify(token: str, intents: int, shard: tuple[int, int] = (0, 1)) -> dict[str, Any]:
    """`op=2 Identify`。token 的格式是 `"QQBot <access_token>"`（不是裸 token）。"""
    return {
        "op": 2,
        "d": {
            "token": f"QQBot {token}",
            "intents": int(intents),
            "shard": [int(shard[0]), int(shard[1])],
            "properties": {"$os": "windows", "$browser": "scml", "$device": "scml"},
        },
    }


def build_resume(token: str, session_id: str, seq: int) -> dict[str, Any]:
    """`op=6 Resume`：断线重连时补发漏掉的事件。"""
    return {
        "op": 6,
        "d": {"token": f"QQBot {token}", "session_id": session_id, "seq": int(seq)},
    }


def build_heartbeat(seq: int | None) -> dict[str, Any]:
    """`op=1 Heartbeat`：`d` 是客户端收到的最新 `s`；首次连接为 null。"""
    return {"op": 1, "d": None if seq is None else int(seq)}


# ---------------------------------------------------------------- 访问凭证

class AccessToken:
    """`access_token` 的获取与缓存。

    官方规则（获取访问凭证）：
    - 有效期默认 7200 秒；
    - 有效期内重复获取返回**同一个**值；
    - 临近过期 60 秒内再获取才会换新。

    所以这里缓存到 `expires_in - 60` 秒；**不每次发消息都去换 token**（那是白花请求）。
    """

    def __init__(
        self,
        app_id: str,
        client_secret: str,
        *,
        base_url: str,
        http: Any,
        timeout: float = 20.0,
        clock: Callable[[], float] = time.monotonic,
        log: Callable[[str], None] = print,
    ) -> None:
        self.app_id = app_id
        self._client_secret = client_secret
        self.base_url = base_url.rstrip("/")
        self._http = http
        self._timeout = timeout
        self._clock = clock
        self._log = log
        self._lock = threading.Lock()
        self._token = ""
        self._refresh_at = 0.0

    def get(self, *, force: bool = False) -> str:
        """取一个可用 token；缓存还没过期就直接返回。"""
        with self._lock:
            now = self._clock()
            if not force and self._token and now < self._refresh_at:
                return self._token
            token, expires_in = self._fetch()
            self._token = token
            # 提前 60 秒换新，避免"刚好卡在过期边界"时一条消息发不出去。
            self._refresh_at = now + max(60.0, expires_in - 60.0)
            self._log("[qqbot] access_token 已刷新")
            return self._token

    def invalidate(self) -> None:
        """接口返回 401 时调用：强制下次重新取。"""
        with self._lock:
            self._token = ""
            self._refresh_at = 0.0

    def _fetch(self) -> tuple[str, float]:
        url = f"{self.base_url}/app/getAppAccessToken"
        body = {"appId": self.app_id, "clientSecret": self._client_secret}
        try:
            response = self._http.post(url, json=body, timeout=self._timeout)
        except Exception as exc:  # noqa: BLE001
            raise QQBotError(f"取 access_token 失败（{type(exc).__name__}: {exc}）") from exc

        try:
            data = response.json()
        except Exception:  # noqa: BLE001
            raise QQBotError(f"取 access_token 失败：HTTP {response.status_code}") from None

        # ⚠️ 这个接口失败时 HTTP 仍是 200，错误在 body 的 code 里（官方文档明确说了）。
        if not isinstance(data, dict) or not data.get("access_token"):
            code = data.get("code") if isinstance(data, dict) else None
            message = data.get("message") if isinstance(data, dict) else ""
            raise QQBotError(f"取 access_token 被拒：{code} {message}".strip(), code=code)

        try:
            expires_in = float(data.get("expires_in") or 7200)
        except (TypeError, ValueError):
            expires_in = 7200.0
        return str(data["access_token"]), expires_in


# ---------------------------------------------------------------- 平台实现

class QQBotPlatform:
    """实现 `Platform` Protocol：`send_text` + `update_card`（+ 表情图片）。

    ## 怎么用

        platform = QQBotPlatform(app_id=..., client_secret=...)
        adapter = MindAdapter(mind, platform)
        platform.start(adapter.handle_message)     # 后台线程收消息
        ...
        platform.stop()

    ## 可注入的依赖（为了离线测）

    - `http`：有 `.post(...)` / `.request(...)` 的对象（默认 `httpx.Client`）
    - `clock`：取当前时间（默认 `time.monotonic`）
    - `ws_connect`：建立 WebSocket（默认 `websockets.connect`，测试不会调它）
    """

    name = "qqbot"

    # 官方接口不认 CQ 码（那是 OneBot 的方言）。
    supports_cq_code = False
    # 但支持"文字 + 单独一条图片"，见 im_adapter._send_reply。
    supports_emote_message = True
    # 一条回复要拆成多个气泡（"一句话一个气泡"），见 im_adapter.split_bubbles。
    split_bubbles = True
    # 支持"内心戏/碎碎念"这类额外气泡（见 config.PERSONA_SIDE_CHAT_*）。
    supports_side_chat = True
    # 气泡数量随内容变化（1~3），不要每条都三个
    supports_bubble_variation = True
    # 允许"人在打字"的首条/气泡延迟（QQ 真机；测试替身不设这个属性）
    supports_human_delay = True

    def __init__(
        self,
        *,
        app_id: str,
        client_secret: str,
        base_url: str = DEFAULT_BASE_URL,
        intents: int = INTENTS_GROUP_AND_C2C,
        log: Callable[[str], None] = print,
        http: Any | None = None,
        clock: Callable[[], float] = time.monotonic,
        reconnect_seconds: float = 3.0,
        http_timeout: float = 20.0,
        queue_size: int = 100,
    ) -> None:
        if not app_id or not client_secret:
            raise ValueError("QQ 官方机器人需要 QQ_BOT_APPID 和 QQ_BOT_SECRET")

        self.app_id = app_id
        self.base_url = base_url.rstrip("/")
        self.intents = int(intents)
        self.log = log
        self.reconnect_seconds = reconnect_seconds
        self.http_timeout = http_timeout

        if http is None:
            import httpx

            http = httpx.Client(timeout=http_timeout)
        self._http = http
        self._token = AccessToken(
            app_id, client_secret, base_url=self.base_url, http=http,
            timeout=http_timeout, clock=clock, log=log,
        )

        self._inbox: queue.Queue[QQBotIncoming] = queue.Queue(maxsize=queue_size)
        self._worker: threading.Thread | None = None
        self._ws_thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._ws_stop = threading.Event()
        self._on_message: Callable[[Any], Any] | None = None
        self._clock = clock

        # 网关状态：RESUME 要靠 session_id + 最新 seq。
        self._session_id = ""
        self._seq: int | None = None
        self._need_identify = True

        # 被动回复的序号：同一个 msg_id 的第几次回复。
        self._reply_seq: dict[str, int] = {}
        self._reply_lock = threading.Lock()
        # 群/单聊是否支持 message_reference；不支持时退化为普通回复。
        self._quote_supported = True

        # 去重：官方明确说同一条 msg_id 可能重复推送。
        self._seen: OrderedDict[str, float] = OrderedDict()
        self._seen_lock = threading.Lock()

    # ------------------------------------------------------------ 启动/停止

    def start(self, on_message: Callable[[Any], Any]) -> None:
        """开始收消息。`on_message` 就是 `adapter.handle_message`。

        ⚠️ 先取一次 token：凭证错了要**立刻报错**，而不是让 WS 线程在后台
        无限重连、用户只看到"它不理我"。
        """
        if self._ws_thread is not None:
            return
        try:
            self._token.get()
        except QQBotError as exc:
            raise RuntimeError(
                f"QQ 机器人凭证获取失败：{exc}。"
                "请检查 .env 里的 QQ_BOT_APPID / QQ_BOT_SECRET。"
            ) from exc

        self._on_message = on_message
        self._stop.clear()
        self._ws_stop.clear()

        self._worker = threading.Thread(
            target=self._work_loop, name="qqbot-worker", daemon=True
        )
        self._worker.start()
        self._ws_thread = threading.Thread(
            target=self._ws_loop, name="qqbot-ws", daemon=True
        )
        self._ws_thread.start()
        self.log(f"[qqbot] 已启动（AppID {self.app_id}）")

    def stop(self, *, timeout: float = 5.0, drain: bool = True) -> None:
        """停止。顺序：先停 WS → 再 drain 队列 → 最后停工作线程。

        ⚠️ 顺序错了会**静默丢消息**（OneBot 版实测过：3 条只处理 1 条）。
        """
        self._ws_stop.set()
        if self._ws_thread is not None:
            self._ws_thread.join(timeout=timeout)
            self._ws_thread = None

        if drain and self._worker is not None:
            deadline = time.time() + timeout
            while not self._inbox.empty() and time.time() < deadline:
                time.sleep(0.05)

        self._stop.set()
        if self._worker is not None:
            self._worker.join(timeout=timeout)
            self._worker = None
        self.log("[qqbot] 已停止")

    # ------------------------------------------------------------ 收（WS）

    def _ws_loop(self) -> None:
        """在独立线程里跑 asyncio（WS 是异步的，适配器是同步的）。"""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._connect_forever())
        finally:
            loop.close()

    async def _connect_forever(self) -> None:
        while not self._ws_stop.is_set():
            try:
                await self._session()
            except _GatewayFatal as exc:
                self.log(f"[qqbot] 网关拒绝连接，停止：{exc}")
                self._ws_stop.set()
                break
            except _Reconnect as exc:
                if self._ws_stop.is_set():
                    break
                self.log(f"[qqbot] 重连：{exc}")
                await asyncio.sleep(self.reconnect_seconds)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                if self._ws_stop.is_set():
                    break
                self.log(
                    f"[qqbot] 连接断开（{type(exc).__name__}: {exc}），"
                    f"{self.reconnect_seconds:.0f} 秒后重连"
                )
                await asyncio.sleep(self.reconnect_seconds)

    async def _session(self) -> None:
        """一次完整的 WS 会话：连网关 → Hello → 登录/恢复 → 心跳 + 收事件。"""
        import websockets

        url = self._gateway_url()
        try:
            async with websockets.connect(
                url, ping_interval=20, ping_timeout=20, max_size=2 ** 22
            ) as socket:
                hello = await asyncio.wait_for(self._recv_json(socket), timeout=15.0)
                if hello.get("op") != 10:
                    raise QQBotError(f"网关没有发 Hello（收到 {hello.get('op')}）")
                data = hello.get("d") or {}
                interval_ms = float(data.get("heartbeat_interval") or 45000)
                await self._login(socket)
                heartbeat = asyncio.create_task(
                    self._heartbeat_loop(socket, max(1.0, interval_ms / 1000.0))
                )
                try:
                    await self._receive_loop(socket)
                finally:
                    heartbeat.cancel()
        except websockets.ConnectionClosed as exc:
            code = exc.code
            if code in _FATAL_CLOSE_CODES:
                raise _GatewayFatal(f"关闭码 {code}") from exc
            if code in _REIDENTIFY_CLOSE_CODES:
                self._session_id = ""
                self._need_identify = True
            raise _Reconnect(f"关闭码 {code}") from exc

    async def _login(self, socket: Any) -> None:
        """有 session 就 RESUME，没有就 IDENTIFY。"""
        token = self._token.get()
        if self._session_id and self._seq is not None and not self._need_identify:
            await socket.send(json.dumps(build_resume(token, self._session_id, self._seq)))
            self.log("[qqbot] 已发送 Resume（尝试恢复会话）")
        else:
            await socket.send(json.dumps(build_identify(token, self.intents)))
            self.log("[qqbot] 已发送 Identify（intents=%d）" % self.intents)

    async def _receive_loop(self, socket: Any) -> None:
        """按 1 秒粒度轮询，保证 stop() 能及时退出。"""
        while not self._ws_stop.is_set():
            try:
                raw = await asyncio.wait_for(socket.recv(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            try:
                payload = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                continue
            if isinstance(payload, dict):
                self._handle_payload(payload, socket)

    async def _heartbeat_loop(self, socket: Any, interval: float) -> None:
        while True:
            await asyncio.sleep(interval)
            await socket.send(json.dumps(build_heartbeat(self._seq)))

    @staticmethod
    async def _recv_json(socket: Any) -> dict[str, Any]:
        raw = await socket.recv()
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _gateway_url(self) -> str:
        """取网关地址；取不到就用官方默认值（不让一条辅助接口挡住主流程）。"""
        try:
            data = self._api_request("GET", "/gateway")
            url = str(data.get("url") or "").strip()
            if url:
                return url
        except Exception as exc:  # noqa: BLE001
            self.log(f"[qqbot] 取网关地址失败，用默认地址：{type(exc).__name__}: {exc}")
        return DEFAULT_WS_URL

    def _handle_payload(self, payload: dict[str, Any], socket: Any) -> None:
        """处理一条网关 payload。

        ⚠️ 这里**只做轻活**（解析 + 入队），绝不调 LLM / 不发慢请求。
        """
        op = payload.get("op")
        if payload.get("s") is not None:
            try:
                self._seq = int(payload["s"])
            except (TypeError, ValueError):
                pass

        if op == 0:
            event_type = payload.get("t")
            if event_type == "READY":
                data = payload.get("d") or {}
                self._session_id = str(data.get("session_id") or "")
                self._need_identify = False
                self.log("[qqbot] 网关就绪（READY）")
                return
            if event_type == "RESUMED":
                self.log("[qqbot] 会话已恢复（RESUMED）")
                return

            incoming = parse_message_event(payload)
            if incoming is None:
                return
            if self._is_duplicate(incoming.message_id):
                return
            try:
                self._inbox.put_nowait(incoming)
            except queue.Full:
                # 队列满 = 处理不过来。**丢掉并告警**，不许静默。
                self.log("[qqbot] ⚠️ 收件箱满了，丢弃一条消息")
            return

        if op == 7:
            # 服务端要求重连；保留 session，重连后可以 Resume。
            raise _Reconnect("服务端要求重连")
        if op == 9:
            # 无效 session：清掉，重连后重新 Identify。
            self._session_id = ""
            self._need_identify = True
            raise _Reconnect("会话无效，重新登录")
        if op == 1:
            # 服务端主动心跳：回一个（不阻塞接收循环）。
            asyncio.get_running_loop().create_task(
                socket.send(json.dumps(build_heartbeat(self._seq)))
            )

    def _is_duplicate(self, message_id: str) -> bool:
        """同一条消息第二次推送 → True。空 id 不去重（宁可多处理，不可错丢）。"""
        if not message_id:
            return False
        now = self._clock()
        with self._seen_lock:
            while self._seen:
                oldest_id, oldest_at = next(iter(self._seen.items()))
                if now - oldest_at <= DEDUPE_TTL_S and len(self._seen) <= DEDUPE_MAX:
                    break
                self._seen.popitem(last=False)
            if message_id in self._seen:
                return True
            self._seen[message_id] = now
        return False

    # ------------------------------------------------------------ 处理（工作线程）

    def _work_loop(self) -> None:
        while not self._stop.is_set():
            try:
                incoming = self._inbox.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                if self._on_message is not None:
                    self._on_message(incoming)
            except Exception as exc:  # noqa: BLE001
                # 一条消息出错不能毁掉整条管线，但**必须留痕**。
                self.log(f"[qqbot] 处理消息出错：{type(exc).__name__}: {exc}")

    # ------------------------------------------------------------ 发（HTTP，同步）

    def _reply_fields(self, reply_to: str, kind: str) -> dict[str, Any]:
        """被动回复需要的 `msg_id` + `msg_seq`；不能被动回复时返回空 dict。"""
        if not reply_to:
            return {}
        seq = self._next_seq(reply_to, kind)
        if seq is None:
            return {}
        return {"msg_id": reply_to, "msg_seq": seq}

    def _next_seq(self, message_id: str, kind: str) -> int | None:
        """同一个 `msg_id` 的第几次回复。超过上限返回 None（降级成主动消息）。"""
        limit = PASSIVE_REPLY_LIMIT.get(kind, 4)
        with self._reply_lock:
            count = self._reply_seq.get(message_id, 0) + 1
            if count > limit:
                self.log(
                    f"[qqbot] ⚠️ 同一条消息的被动回复超过 {limit} 次，"
                    "本次降级为主动消息（可能受频控/用户开关限制）"
                )
                return None
            self._reply_seq[message_id] = count
            if len(self._reply_seq) > 1000:
                # 只保留最近的 500 条，防止常驻进程内存无限长。
                for key in list(self._reply_seq)[:500]:
                    self._reply_seq.pop(key, None)
        return count

    def passive_reply_limit(self, chat_id: str) -> int:
        """这个会话最多被动回复几次（单聊 4 / 群 5）。"""
        kind, _target = split_chat_id(chat_id)
        return int(PASSIVE_REPLY_LIMIT.get(kind, 4))

    def send_text(self, chat_id: str, text: str, reply_to: str = "",
                  *, quote: bool = False) -> str | None:
        """发一条文本。失败**返回 None 但记日志**，不抛异常。

        为什么失败不抛：`MindAdapter` 的容错原则是"用户必须收到点什么"，
        抛出去会让整轮失败。
        """
        if not text:
            return None
        kind, target = split_chat_id(chat_id)
        if not target:
            self.log(f"[qqbot] 坏的 chat_id：{chat_id!r}")
            return None

        body: dict[str, Any] = {"content": text, "msg_type": 0}
        fields = self._reply_fields(reply_to, kind)
        body.update(fields)
        quoted = False
        # 只给同一条用户消息的**第一条**回复加引用，避免每条气泡都带引用。
        if (
            quote
            and reply_to
            and len(fields) >= 2
            and int(fields.get("msg_seq") or 0) == 1
            and getattr(config, "QQ_QUOTE_ENABLED", True)
            and self._quote_supported
        ):
            body["message_reference"] = {
                "message_id": reply_to,
                "ignore_get_message_error": True,
            }
            quoted = True
        try:
            data = self._api_request("POST", messages_path(kind, target), body)
        except Exception as exc:  # noqa: BLE001
            error_text = str(exc)
            # msg_id 过期/被动回复次数用尽 → 这是业务错误，不能靠去掉引用重试。
            if not quoted or "40034005" in error_text or "msg_id" in error_text:
                self.log(f"[qqbot] 发送失败：{type(exc).__name__}: {exc}")
                return None
            # 群/单聊接口不支持 message_reference 时，退化为普通被动回复。
            # 只记一次并关掉引用，避免每条消息都多一次失败请求。
            self._quote_supported = False
            self.log(
                f"[qqbot] 引用回复不可用，本次起退化为普通回复："
                f"{type(exc).__name__}: {exc}"
            )
            body.pop("message_reference", None)
            try:
                data = self._api_request("POST", messages_path(kind, target), body)
            except Exception as exc2:  # noqa: BLE001
                self.log(f"[qqbot] 发送失败：{type(exc2).__name__}: {exc2}")
                return None
        return str(data.get("id") or "") or None

    def send_emote(self, chat_id: str, name: str, reply_to: str = "") -> str | None:
        """发一张表情包（单独一条图片消息，`msg_type=7`）。

        官方接口发图分两步：**先上传拿 `file_info`，再用 `msg_type=7` 发**。
        `file_data` 用 base64（超过 5M 要走分片上传，本版没做 —— 表情包一般远小于它）。

        ⚠️ 找不到文件 / 太大 / 上传失败时**返回 None 并记日志**，不抛异常：
        表情包是装饰，不能因为它毁掉一条回答。
        """
        try:
            from memory.emotes import resolve

            path = resolve(name)
        except Exception as exc:  # noqa: BLE001
            self.log(f"[qqbot] 表情查找失败（{name}）：{type(exc).__name__}: {exc}")
            return None
        if path is None:
            self.log(f"[qqbot] 没有这个表情：{name}（跳过，不静默吞文字）")
            return None

        data = path.read_bytes()
        if len(data) > IMAGE_UPLOAD_MAX_BYTES:
            self.log(f"[qqbot] 表情 {path.name} 超过 5M，跳过（需要分片上传）")
            return None

        kind, target = split_chat_id(chat_id)
        if not target:
            return None
        upload = {
            "file_type": 1,
            "file_data": base64.b64encode(data).decode("ascii"),
            "srv_send_msg": False,
        }
        try:
            uploaded = self._api_request("POST", files_path(kind, target), upload)
            file_info = str(uploaded.get("file_info") or "")
            if not file_info:
                self.log(f"[qqbot] 表情上传没有返回 file_info：{name}")
                return None
            body: dict[str, Any] = {"msg_type": 7, "media": {"file_info": file_info}}
            body.update(self._reply_fields(reply_to, kind))
            sent = self._api_request("POST", messages_path(kind, target), body)
        except Exception as exc:  # noqa: BLE001
            self.log(f"[qqbot] 发表情失败（{name}）：{type(exc).__name__}: {exc}")
            return None
        return str(sent.get("id") or "") or None

    def update_card(self, chat_id: str, card: dict, reply_to: str = "") -> str | None:
        """QQ 官方接口的卡片要模板权限，本版**如实返回 None，不假装支持**。"""
        self.log("[qqbot] update_card 未实现（需要申请卡片/模板权限）")
        return None

    # ------------------------------------------------------------ HTTP 基础

    def _api_request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        retry_auth: bool = True,
    ) -> dict[str, Any]:
        """调一次 OpenAPI。鉴权头是 `QQBot <token>`；401 时换 token 重试一次。"""
        token = self._token.get()
        headers = {
            "Authorization": f"QQBot {token}",
            "Content-Type": "application/json; charset=utf-8",
        }
        url = f"{self.base_url}{path}"
        try:
            response = self._http.request(
                method, url, json=payload, headers=headers, timeout=self.http_timeout
            )
        except Exception as exc:  # noqa: BLE001
            raise QQBotError(f"请求 {path} 失败（{type(exc).__name__}: {exc}）") from exc

        if response.status_code == 401 and retry_auth:
            self._token.invalidate()
            return self._api_request(method, path, payload, retry_auth=False)

        text = getattr(response, "text", "") or ""
        try:
            data = response.json()
        except Exception:  # noqa: BLE001
            raise QQBotError(f"HTTP {response.status_code}：{text[:200]}") from None

        # ⚠️ 业务错误在 body 的 err_code 里，HTTP 可能仍是 200。
        if isinstance(data, dict) and data.get("err_code") not in (None, 0):
            code = data.get("err_code")
            message = data.get("message") or ""
            raise QQBotError(f"接口错误 {code}：{message}", code=code)
        if response.status_code >= 400:
            raise QQBotError(f"HTTP {response.status_code}：{text[:200]}")
        return data if isinstance(data, dict) else {}
