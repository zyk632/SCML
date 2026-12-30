"""QQ 官方平台（API v2）验收：协议解析 / 鉴权 / 发送 / 去重 / 线程模型。

## 这个批次防什么

官方接口的错**不会崩**，而是悄悄错：

- **群聊和单聊撞车**（`chat_id` 编码错 → 群消息被当成私聊写进记忆）
- **被动回复丢了 `msg_id`**（消息发出去，但不在原消息下面，且受主动消息频控）
- **`msg_seq` 不递增**（同一条消息的第二次回复被平台去重拒掉）
- **token 过期不刷新**（跑两小时后所有发送静默失败）
- **同一条消息被重复处理**（平台会重复推送，官方文档明确要求按 `msg_id` 去重）
- **LLM 卡在 WS 的 asyncio 循环里**（真机上"回一句卡十秒"）

## 跑法

    python verify_qqbot.py
"""

from __future__ import annotations

import base64
import json
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

_passed = 0
_failed = 0
_failures: list[str] = []

_INJECTIONS = {
    "group_as_c2c": lambda: _inject_group_as_c2c(),
    "no_token_refresh": lambda: _inject_no_token_refresh(),
    "silent_send_failure": lambda: _inject_silent_send_failure(),
    "no_msg_id": lambda: _inject_no_msg_id(),
    "no_dedupe": lambda: _inject_no_dedupe(),
    "wrong_intents": lambda: _inject_wrong_intents(),
}


def _inject_group_as_c2c() -> None:
    """群聊的 chat_id 也编码成 `c2c:` → 和单聊撞车。"""
    from platforms import qqbot as qb

    original = qb.parse_message_event

    def patched(payload):
        incoming = original(payload)
        if incoming is not None and incoming.chat_id.startswith(qb.CHAT_GROUP):
            incoming.chat_id = incoming.chat_id.replace(qb.CHAT_GROUP, qb.CHAT_C2C)
        return incoming

    qb.parse_message_event = patched


def _inject_no_token_refresh() -> None:
    """token 过期也不刷新（一直用缓存）。"""
    from platforms import qqbot as qb

    qb.AccessToken.get = lambda self, force=False: self._token or self._fetch()[0]


def _inject_silent_send_failure() -> None:
    """发送失败时假装成功。"""
    from platforms import qqbot as qb

    qb.QQBotPlatform.send_text = lambda self, chat_id, text, reply_to="": "fake-id"


def _inject_no_msg_id() -> None:
    """被动回复不带 msg_id（消息仍能发，但不是"回复"）。"""
    from platforms import qqbot as qb

    original = qb.QQBotPlatform._reply_fields

    def patched(self, reply_to, kind):
        if reply_to:
            return {"msg_seq": 1}
        return original(self, reply_to, kind)

    qb.QQBotPlatform._reply_fields = patched


def _inject_no_dedupe() -> None:
    """关掉去重（平台重复推送就重复处理）。"""
    from platforms import qqbot as qb

    qb.QQBotPlatform._is_duplicate = lambda self, message_id: False


def _inject_wrong_intents() -> None:
    """intents 少了 GROUP_AND_C2C_EVENT（1<<25）→ 收不到单聊/群@。"""
    from platforms import qqbot as qb

    qb.INTENTS_GROUP_AND_C2C = 513


def _apply_injection() -> str:
    import os

    key = os.environ.get("SCML_INJECT", "").strip()
    if not key:
        return ""
    if key not in _INJECTIONS:
        raise SystemExit(f"未知的故障注入类型：{key}（可选 {sorted(_INJECTIONS)}）")
    _INJECTIONS[key]()
    return key


_INJECTED = _apply_injection()


def check(label: str, ok: bool, detail: str = "") -> None:
    global _passed, _failed
    if ok:
        _passed += 1
        print(f"  [OK]   {label}")
    else:
        _failed += 1
        _failures.append(f"{label} {detail}".strip())
        print(f"  [FAIL] {label} {detail}".rstrip())


def section(title: str) -> None:
    print(f"\n=== {title} ===")


# ---------------------------------------------------------------- 测试替身

class FakeResponse:
    def __init__(self, data: dict | None = None, *, status: int = 200, text: str = "") -> None:
        self._data = data if data is not None else {}
        self.status_code = status
        self.text = text or json.dumps(self._data, ensure_ascii=False)

    def json(self) -> dict:
        if self.status_code >= 500 and not self._data:
            raise ValueError("not json")
        return self._data


class FakeHTTP:
    """记录调用；`post` 用于换 token，`request` 用于 OpenAPI。"""

    def __init__(self) -> None:
        self.post_calls: list[dict] = []
        self.request_calls: list[dict] = []
        self.post_responses: list[FakeResponse] = []
        self.request_responses: list[FakeResponse] = []

    def post(self, url: str, json: dict | None = None, timeout: float | None = None):
        self.post_calls.append({"url": url, "json": json, "timeout": timeout})
        if self.post_responses:
            return self.post_responses.pop(0)
        return FakeResponse({"access_token": "tok-1", "expires_in": "7200"})

    def request(self, method: str, url: str, json=None, headers=None, timeout=None):
        self.request_calls.append(
            {"method": method, "url": url, "json": json, "headers": headers, "timeout": timeout}
        )
        if self.request_responses:
            return self.request_responses.pop(0)
        return FakeResponse({"id": "mid-1", "timestamp": "2026-10-19T18:00:00+08:00"})


def c2c_payload(text: str = "在吗", message_id: str = "M1", openid: str = "U1") -> dict:
    return {
        "op": 0, "s": 1, "t": "C2C_MESSAGE_CREATE",
        "id": "E1",
        "d": {
            "id": message_id,
            "author": {"id": openid, "user_openid": openid, "bot": False},
            "content": text,
            "message_type": 0,
            "timestamp": "2026-10-19T18:00:00+08:00",
        },
    }


def group_payload(text: str = " 大家好 ", group: str = "G1") -> dict:
    return {
        "op": 0, "s": 2, "t": "GROUP_AT_MESSAGE_CREATE",
        "d": {
            "id": "M2",
            "author": {"id": "U2", "member_openid": "U2", "bot": False},
            "content": text,
            "group_openid": group,
            "message_type": 0,
        },
    }


def main() -> int:
    if _INJECTED:
        print(f"（故障注入已生效：{_INJECTED} —— 本次理应报错）")

    from platforms import qqbot as qb

    fake = FakeHTTP()
    platform = qb.QQBotPlatform(
        app_id="app-1", client_secret="secret-1", http=fake,
        log=lambda *_: None, clock=lambda: 0.0,
    )

    # ------------------------------------------------------------ 1
    section("1. 事件解析：只认单聊/群@，其它一律忽略")
    got = qb.parse_message_event(c2c_payload())
    check("★ 单聊 → chat_id 是 `c2c:<user_openid>`",
          got is not None and got.chat_id == "c2c:U1",
          f"实际 {got.chat_id if got else None}")
    check("★ 文本带过来", got is not None and got.text == "在吗")
    check("★ 消息 id 带过来（被动回复要用它）", got is not None and got.message_id == "M1")

    got_g = qb.parse_message_event(group_payload())
    check("★★ 群@ → chat_id 是 `group:<group_openid>`（不能和单聊撞车）",
          got_g is not None and got_g.chat_id == "group:G1",
          f"实际 {got_g.chat_id if got_g else None}")
    check("★ 群消息的 content 去掉首尾空白", got_g is not None and got_g.text == "大家好")

    # ★ 附件：不解析它，机器人就"看不到图片"（2026-10-19 真机首测抓到）
    with_image = c2c_payload()
    with_image["d"]["attachments"] = [
        {"url": "https://example.com/a.png", "content_type": "image/png", "filename": "a.png"},
        {"url": "https://example.com/v.mp4", "content_type": "video/mp4", "filename": "v.mp4"},
    ]
    incoming_media = qb.parse_message_event(with_image)
    check("★★ 图片/视频附件被带进入站消息",
          incoming_media is not None and len(incoming_media.attachments) == 2,
          str(incoming_media.attachments if incoming_media else None))
    check("★ 附件里的 content_type 保留",
          incoming_media is not None
          and incoming_media.attachments[0].get("content_type") == "image/png")

    # 纯图片消息：content 为空，但附件必须放行（2026-10-20 真机事故）
    image_only = c2c_payload(text="")
    image_only["d"]["attachments"] = [
        {"url": "https://example.com/only.png", "content_type": "image/png"}
    ]
    only = qb.parse_message_event(image_only)
    check("★★ 纯图片消息（content 为空）**不能被丢掉**",
          only is not None and only.text == "" and len(only.attachments) == 1,
          repr(only))

    for label, event in [
        ("READY", {"op": 0, "t": "READY", "d": {}}),
        ("其他事件（加好友）", {"op": 0, "t": "FRIEND_ADD", "d": {"id": "x"}}),
        ("非 Dispatch", {"op": 10, "d": {"heartbeat_interval": 45000}}),
    ]:
        check(f"★ {label} → 忽略（None）", qb.parse_message_event(event) is None)

    bot_payload = c2c_payload()
    bot_payload["d"]["author"]["bot"] = True
    check("★ 机器人自己的消息 → 忽略（防两个 bot 互相刷屏）",
          qb.parse_message_event(bot_payload) is None)
    empty_payload = c2c_payload(text="   ")
    check("★ 空文本 → None（不回复废话）", qb.parse_message_event(empty_payload) is None)
    check("★ 非 dict → None（不崩）", qb.parse_message_event("bad") is None)

    # ------------------------------------------------------------ 2
    section("2. chat_id 编解码 / 端点路径")
    check("c2c 能拆开", qb.split_chat_id("c2c:abc") == ("c2c", "abc"))
    check("group 能拆开", qb.split_chat_id("group:g1") == ("group", "g1"))
    check("坏输入当单聊（不崩）", qb.split_chat_id("坏id") == ("c2c", "坏id"))
    check("单聊路径 /v2/users/...", qb.messages_path("c2c", "U1") == "/v2/users/U1/messages")
    check("群聊路径 /v2/groups/...", qb.messages_path("group", "G1") == "/v2/groups/G1/messages")

    # ------------------------------------------------------------ 3
    section("3. ★ 鉴权：token 格式、intents、缓存与刷新")
    identify = qb.build_identify("tok-1", qb.INTENTS_GROUP_AND_C2C)
    check("★ token 要写成 `QQBot <token>`",
          identify["d"]["token"] == "QQBot tok-1", str(identify["d"]["token"]))
    check("★★ intents 必须包含 GROUP_AND_C2C_EVENT（1<<25）",
          int(identify["d"]["intents"]) & (1 << 25),
          f"实际 {identify['d']['intents']}")

    clock = {"now": 0.0}
    fake2 = FakeHTTP()
    token = qb.AccessToken(
        "app-1", "secret-1", base_url=qb.DEFAULT_BASE_URL, http=fake2,
        clock=lambda: clock["now"], log=lambda *_: None,
    )
    first = token.get()
    second = token.get()
    check("★ 有效期内复用同一个 token（不重复请求）",
          first == second == "tok-1" and len(fake2.post_calls) == 1,
          f"请求 {len(fake2.post_calls)} 次")
    clock["now"] = 7200.0 - 61
    token.get()
    check("★ 还没到刷新点 → 仍然复用", len(fake2.post_calls) == 1,
          f"请求 {len(fake2.post_calls)} 次")
    clock["now"] = 7200.0 - 59
    token.get()
    check("★★ 临近过期（60 秒内）→ 换新 token", len(fake2.post_calls) == 2,
          f"请求 {len(fake2.post_calls)} 次")

    fake3 = FakeHTTP()
    fake3.post_responses = [FakeResponse({"code": 100016, "message": "invalid appid or secret"})]
    bad = qb.AccessToken(
        "app", "bad", base_url=qb.DEFAULT_BASE_URL, http=fake3,
        clock=lambda: 0.0, log=lambda *_: None,
    )
    try:
        bad.get()
        check("★★ 凭证错要抛错（不能静默）", False)
    except qb.QQBotError as exc:
        check("★★ 凭证错要抛错（不能静默）", "100016" in str(exc), str(exc))

    # ------------------------------------------------------------ 4
    section("4. ★ 发送：路径 / 鉴权头 / 被动回复 msg_id + msg_seq")
    fake4 = FakeHTTP()
    platform = qb.QQBotPlatform(
        app_id="app-1", client_secret="secret-1", http=fake4,
        log=lambda *_: None, clock=lambda: 0.0,
    )
    mid = platform.send_text("c2c:U1", "你好", "M1")
    call = fake4.request_calls[-1]
    check("★ 返回平台消息 id", mid == "mid-1", f"实际 {mid!r}")
    check("★ 单聊发到 /v2/users/U1/messages",
          call["url"].endswith("/v2/users/U1/messages"), call["url"])
    check("★ 鉴权头是 `QQBot <token>`",
          call["headers"]["Authorization"] == "QQBot tok-1",
          call["headers"]["Authorization"])
    check("★ 文本消息 msg_type=0 且带 content",
          call["json"]["msg_type"] == 0 and call["json"]["content"] == "你好",
          str(call["json"]))
    check("★★ 被动回复带 msg_id（否则不是回复）",
          call["json"].get("msg_id") == "M1", str(call["json"]))
    check("★ msg_seq 从 1 开始", call["json"].get("msg_seq") == 1)
    check("★★ 默认不引用（附近回复引用太冗余）",
          "message_reference" not in call["json"], str(call["json"]))

    platform.send_text("c2c:U1", "第二句", "M1")
    check("★★ 第二条气泡不带引用（避免每条都挂引用）",
          "message_reference" not in fake4.request_calls[-1]["json"],
          str(fake4.request_calls[-1]["json"]))
    check("★★ 同一条消息的第二次回复 msg_seq 递增到 2",
          fake4.request_calls[-1]["json"].get("msg_seq") == 2,
          str(fake4.request_calls[-1]["json"]))

    platform.send_text("group:G1", "大家好", "M2")
    check("★ 群聊发到 /v2/groups/G1/messages",
          fake4.request_calls[-1]["url"].endswith("/v2/groups/G1/messages"))

    for _ in range(2):
        platform.send_text("c2c:U1", "补", "M1")
    platform.send_text("c2c:U1", "第四次之后", "M1")
    last = fake4.request_calls[-1]["json"]
    check("★★ 超过单聊 4 次被动回复 → 降级为主动消息（不再带 msg_id）",
          "msg_id" not in last, str(last))

    # ------------------------------------------------------------ 5
    section("5. ★ 失败不静默：网络错 / 业务错误码")
    logs: list[str] = []
    fake5 = FakeHTTP()
    fake5.request_responses = [FakeResponse({}, status=500, text="boom")]
    bad_platform = qb.QQBotPlatform(
        app_id="app-1", client_secret="secret-1", http=fake5,
        log=logs.append, clock=lambda: 0.0,
    )
    check("★★ 发送失败 → 返回 None（不抛异常）",
          bad_platform.send_text("c2c:U1", "你好") is None)
    check("★★ 但必须留痕（不许静默失败）",
          any("发送失败" in line for line in logs), str(logs))

    fake6 = FakeHTTP()
    fake6.request_responses = [
        FakeResponse({"err_code": 40034005, "message": "回复消息msg_id已过期"})
    ]
    logs2: list[str] = []
    expired = qb.QQBotPlatform(
        app_id="app-1", client_secret="secret-1", http=fake6,
        log=logs2.append, clock=lambda: 0.0,
    )
    check("★★ 业务错误码（err_code）→ 返回 None",
          expired.send_text("c2c:U1", "你好", "M1") is None)
    check("★★ 业务错误码要写进日志（含错误号，方便查文档）",
          any("40034005" in line for line in logs2), str(logs2))

    check("★ 坏的 chat_id 返回 None 不崩",
          platform.send_text("", "x") is None)

    # ------------------------------------------------------------ 6
    section("6. ★★ 表情：先 base64 上传，再 msg_type=7 单独发一条")
    with tempfile.TemporaryDirectory() as tmp:
        image = Path(tmp) / "thumbs-up.gif"
        raw = b"GIF89a" + b"\x00" * 32
        image.write_bytes(raw)
        fake7 = FakeHTTP()
        fake7.request_responses = [
            FakeResponse({"file_info": "FILE-INFO-1"}),
            FakeResponse({"id": "img-1"}),
        ]
        emote_platform = qb.QQBotPlatform(
            app_id="app-1", client_secret="secret-1", http=fake7,
            log=lambda *_: None, clock=lambda: 0.0,
        )
        with patch("memory.emotes.resolve", return_value=image):
            sent = emote_platform.send_emote("c2c:U1", "thumbs-up", "M1")
        upload = fake7.request_calls[0]
        send = fake7.request_calls[1]
        check("★ 表情发送成功返回 id", sent == "img-1", f"实际 {sent!r}")
        check("★ 上传走 /v2/users/U1/files",
              upload["url"].endswith("/v2/users/U1/files"), upload["url"])
        check("★★ file_data 是 base64（官方接口要的）",
              base64.b64decode(upload["json"]["file_data"]) == raw)
        check("★ 上传时 file_type=1（图片）", upload["json"]["file_type"] == 1)
        check("★★ 发图消息 msg_type=7 且带 file_info",
              send["json"]["msg_type"] == 7
              and send["json"]["media"]["file_info"] == "FILE-INFO-1",
              str(send["json"]))
        check("★ 表情也是被动回复（带 msg_id + seq）",
              send["json"].get("msg_id") == "M1" and send["json"].get("msg_seq") == 1)

        logs3: list[str] = []
        missing = qb.QQBotPlatform(
            app_id="app-1", client_secret="secret-1", http=FakeHTTP(),
            log=logs3.append, clock=lambda: 0.0,
        )
        with patch("memory.emotes.resolve", return_value=None):
            check("★ 找不到表情 → 返回 None 不崩",
                  missing.send_emote("c2c:U1", "nope", "M1") is None)
        check("★ 找不到表情要留痕", any("没有这个表情" in line for line in logs3), str(logs3))

    # ------------------------------------------------------------ 7
    section("7. ★★ 去重：平台会重复推送同一条 msg_id")
    clock2 = {"now": 100.0}
    dedupe_platform = qb.QQBotPlatform(
        app_id="app-1", client_secret="secret-1", http=FakeHTTP(),
        log=lambda *_: None, clock=lambda: clock2["now"],
    )
    check("第一次见 → 不是重复", dedupe_platform._is_duplicate("msg-1") is False)
    check("第二次见 → 是重复（不重复回答）",
          dedupe_platform._is_duplicate("msg-1") is True)
    check("别的消息不受影响", dedupe_platform._is_duplicate("msg-2") is False)
    clock2["now"] += qb.DEDUPE_TTL_S + 1
    check("超过去重窗口后，同一条可以再处理（防永久屏蔽）",
          dedupe_platform._is_duplicate("msg-1") is False)

    # ------------------------------------------------------------ 8
    section("8. ★★ 线程模型：处理不能在 WS 的 asyncio 循环里跑")
    seen: list[str] = []

    class FakeIncoming:
        def __init__(self, text: str) -> None:
            self.text = text
            self.chat_id = "c2c:U1"

    def slow_handler(incoming) -> None:
        time.sleep(0.2)
        seen.append(incoming.text)

    threaded = qb.QQBotPlatform(
        app_id="app-1", client_secret="secret-1", http=FakeHTTP(),
        log=lambda *_: None, clock=lambda: 0.0,
    )
    threaded._on_message = slow_handler
    threaded._worker = threading.Thread(target=threaded._work_loop, daemon=True)
    threaded._worker.start()

    started = time.time()
    for text in ("a", "b", "c"):
        threaded._inbox.put_nowait(FakeIncoming(text))
    elapsed = time.time() - started
    check("★★★ 投递消息不阻塞主线程（LLM 慢不卡收消息）",
          elapsed < 0.2, f"实际 {elapsed:.3f}s")
    threaded.stop(timeout=5.0)
    check("★★ 停止时队列被排空（3 条都处理了）", len(seen) == 3, f"实际 {len(seen)} 条")

    # ------------------------------------------------------------ 9
    section("9. 网关 payload：READY / 重连 / 无效 session")
    socket = type("FakeSocket", (), {})()
    gateway = qb.QQBotPlatform(
        app_id="app-1", client_secret="secret-1", http=FakeHTTP(),
        log=lambda *_: None, clock=lambda: 0.0,
    )
    gateway._handle_payload(
        {"op": 0, "s": 1, "t": "READY", "d": {"session_id": "sess-1"}}, socket
    )
    check("★ READY 记下 session_id（断线后用 Resume）",
          gateway._session_id == "sess-1" and gateway._need_identify is False)
    gateway._inbox.queue.clear()
    gateway._handle_payload(c2c_payload(), socket)
    check("★ 单聊事件入队", gateway._inbox.qsize() == 1)
    gateway._handle_payload(c2c_payload(), socket)
    check("★★ 重复推送的同一条不重复入队", gateway._inbox.qsize() == 1)

    try:
        gateway._handle_payload({"op": 7, "d": None}, socket)
        check("★ op=7 要求重连 → 抛 _Reconnect", False)
    except qb._Reconnect:
        check("★ op=7 要求重连 → 抛 _Reconnect", True)
    try:
        gateway._handle_payload({"op": 9, "d": None}, socket)
        check("★ op=9 无效 session → 清 session 并重连",
              gateway._session_id == "" and gateway._need_identify is True)
    except qb._Reconnect:
        check("★ op=9 无效 session → 清 session 并重连",
              gateway._session_id == "" and gateway._need_identify is True)

    # ------------------------------------------------------------ 10
    section("10. 边界：update_card 如实说没实现")
    notes: list[str] = []
    qb.QQBotPlatform(
        app_id="app-1", client_secret="secret-1", http=FakeHTTP(),
        log=notes.append, clock=lambda: 0.0,
    ).update_card("c2c:U1", {"x": 1})
    check("★ update_card 返回 None 且说明未实现（不假装支持）",
          any("未实现" in line for line in notes), str(notes))

    # ------------------------------------------------------------ 汇总
    print(f"\n{'=' * 52}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("\n失败明细：")
        for item in _failures:
            print(f"  - {item}")
    print(f"SCML-VERIFY passed={_passed} failed={_failed}")
    return 1 if _failed else 0


if __name__ == "__main__":
    sys.exit(main())
