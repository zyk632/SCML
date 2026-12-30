"""QQ 平台（OneBot 11）验收：协议解析 / 发送 / 线程模型。

## 这个批次防什么

QQ 这条路**没有官方接口**，全靠协议约定。写错了的表现不是崩溃，而是：

- **私聊和群聊撞车**（`chat_id` 编码错了 → 群消息被当成私聊存进记忆）
- **发送失败但静默**（用户觉得"它不理我"）
- **WS 的 asyncio 循环被 LLM 卡死**（收不到新消息、心跳超时断开）

第三条是最隐蔽的 —— 它在测试里跑得很好，**一上真号就变成"回一句卡十秒"**。

## 跑法

    python verify_onebot.py
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

_passed = 0
_failed = 0
_failures: list[str] = []

_INJECTIONS = {
    "group_as_private": lambda: _inject_group_as_private(),
    "send_silent_failure": lambda: _inject_send_silent_failure(),
    "llm_in_ws_loop": lambda: _inject_llm_in_ws_loop(),
}


def _inject_group_as_private() -> None:
    """群聊的 `chat_id` 也编码成 `private:` → 和私聊撞车。"""
    from platforms import onebot as ob

    original = ob.parse_event

    def patched(event):
        incoming = original(event)
        if incoming is not None and incoming.chat_id.startswith(ob.CHAT_GROUP):
            incoming.chat_id = incoming.chat_id.replace(ob.CHAT_GROUP, ob.CHAT_PRIVATE)
        return incoming

    ob.parse_event = patched


def _inject_send_silent_failure() -> None:
    """发送失败时**假装成功**（返回一个假 id）。"""
    from platforms import onebot as ob

    def patched(self, chat_id, text, reply_to=""):
        return "fake-message-id"

    ob.OneBotPlatform.send_text = patched


def _inject_llm_in_ws_loop() -> None:
    """把消息处理直接放在 WS 的 asyncio 循环里（不起工作线程）。

    这是最隐蔽的错误：测试里看不出，真机上 LLM 一慢整条连接就卡死。
    """
    from platforms import onebot as ob

    # ⚠️ 改 _work_loop，不是 start。
    #    测试里没调 start()（它直接起一个线程跑 _work_loop），
    #    所以改 start 完全打不到。
    #    又学到了：注入要打在**测试真正走到的那条路**上。
    ob.OneBotPlatform._work_loop = lambda self: None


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


def main() -> int:
    if _INJECTED:
        print(f"（故障注入已生效：{_INJECTED} —— 本次理应报错）")

    from platforms.onebot import (
        CHAT_GROUP, CHAT_PRIVATE, OneBotIncoming, OneBotPlatform,
        parse_event, split_chat_id,
    )

    # ------------------------------------------------------------ 1
    section("1. 事件解析：只认消息，其它一律忽略")

    private_event = {
        "post_type": "message", "message_type": "private",
        "user_id": 10001, "raw_message": "在吗", "message_id": 7,
    }
    got = parse_event(private_event)
    check("★ 私聊消息 → chat_id 是 `private:<user_id>`",
          got is not None and got.chat_id == f"{CHAT_PRIVATE}10001",
          f"实际 {got.chat_id if got else None}")
    check("★ 文本原样带过来", got is not None and got.text == "在吗")
    check("★ 消息 id 带过来", got is not None and got.message_id == "7")

    group_event = {
        "post_type": "message", "message_type": "group",
        "group_id": 20002, "user_id": 10001, "raw_message": "大家好", "message_id": 8,
    }
    got_g = parse_event(group_event)
    check("★★ 群聊 → chat_id 是 `group:<group_id>`（**不能和私聊撞车**）",
          got_g is not None and got_g.chat_id == f"{CHAT_GROUP}20002",
          f"实际 {got_g.chat_id if got_g else None}")

    for label, event in [
        ("notice（入群等）", {"post_type": "notice", "notice_type": "group_increase"}),
        ("meta_event（心跳）", {"post_type": "meta_event"}),
        ("message_request（加好友）", {"post_type": "request"}),
    ]:
        check(f"★ {label} → 忽略（None）", parse_event(event) is None)

    for label, event in [
        ("空文本", {"post_type": "message", "message_type": "private",
                    "user_id": 1, "raw_message": "   "}),
        ("私聊缺 user_id", {"post_type": "message", "message_type": "private",
                            "raw_message": "hi"}),
        ("群聊缺 group_id", {"post_type": "message", "message_type": "group",
                             "user_id": 1, "raw_message": "hi"}),
        ("非 dict", "not a dict"),
    ]:
        check(f"★ {label} → None（不崩）", parse_event(event) is None)

    # ------------------------------------------------------------ 2
    section("2. `chat_id` 编解码（私聊/群聊必须能分开）")

    check("private 能拆开", split_chat_id("private:123") == ("private", "123"))
    check("group 能拆开", split_chat_id("group:456") == ("group", "456"))
    check("坏输入不崩（当私聊处理）", split_chat_id("坏id") == ("private", "坏id"))
    check("空串不崩", split_chat_id("") == ("private", ""))

    # ------------------------------------------------------------ 3
    section("3. ★ 发送：成功返回 id，失败**返回 None 但记日志**")

    platform = OneBotPlatform(log=lambda *_: None)
    fake_ok = {"status": "ok", "retcode": 0,
               "data": {"message_id": 12345}}
    with patch("httpx.post") as post:
        post.return_value.json.return_value = fake_ok
        post.return_value.status_code = 200
        mid = platform.send_text("private:10001", "你好")
    check("★ 成功时返回平台消息 id", mid == "12345", f"实际 {mid!r}")
    check("★ 调的是 send_private_msg",
          post.call_args[1]["json"]["action"] == "send_private_msg",
          str(post.call_args[1]["json"]))
    check("★ user_id 是**数字**（协议要求，不是字符串）",
          post.call_args[1]["json"]["params"]["user_id"] == 10001,
          str(post.call_args[1]["json"]["params"]))

    with patch("httpx.post") as post:
        post.return_value.json.return_value = fake_ok
        platform.send_text("group:20002", "大家好")
    check("★ 群聊调 send_group_msg",
          post.call_args[1]["json"]["action"] == "send_group_msg")
    check("★ 群聊传 group_id",
          post.call_args[1]["json"]["params"]["group_id"] == 20002)

    logs: list[str] = []
    bad_platform = OneBotPlatform(log=logs.append)
    with patch("httpx.post") as post:
        post.side_effect = RuntimeError("连接被拒绝")
        mid = bad_platform.send_text("private:10001", "你好")
    check("★★ 发送失败 → 返回 None（**不抛异常**）", mid is None)
    check("★★ 但**必须留痕**（不许静默失败）",
          any("发送失败" in line for line in logs), str(logs))

    check("★ 坏的 chat_id 返回 None 不崩",
          OneBotPlatform(log=lambda *_: None).send_text("", "x") is None)

    # ------------------------------------------------------------ 4
    section("4. ★★★ 线程模型：处理**不能**在 WS 的 asyncio 循环里跑")

    # 用一个会阻塞的 on_message 模拟"LLM 很慢"
    seen: list[str] = []
    import threading
    import time

    class FakeIncoming:
        def __init__(self, text):
            self.text = text

    def slow_handler(incoming):
        time.sleep(0.3)          # 模拟 LLM 调用
        seen.append(incoming.text)

    platform2 = OneBotPlatform(log=lambda *_: None)
    platform2._on_message = slow_handler
    # 不真的连 WS，只启动工作线程
    platform2._worker = threading.Thread(target=platform2._work_loop, daemon=True)
    platform2._worker.start()

    started = time.time()
    for text in ("a", "b", "c"):
        platform2._inbox.put_nowait(FakeIncoming(text))
    # 主线程**必须立刻返回**（不阻塞在 LLM 上）
    put_done = time.time() - started
    check("★★★ 投递消息**不阻塞主线程**（LLM 慢不该卡住收消息）",
          put_done < 0.2, f"实际 {put_done:.3f}s")

    platform2.stop()
    check("★★ 后台线程确实处理了（3 条都到了）", len(seen) == 3, f"实际 {len(seen)} 条")

    # ------------------------------------------------------------ 5
    section("5. 边界：update_card 如实说没实现")

    note: list[str] = []
    OneBotPlatform(log=note.append).update_card("private:1", {"x": 1})
    check("★ update_card 返回 None 且**说明未实现**（不假装支持）",
          any("未实现" in line for line in note), str(note))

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
