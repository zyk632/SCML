"""单会话停服（封禁）验收（2026-10-27）。

## 这一批防什么

用户原话：

> 貌似可以加针对单个用户的关闭服务 毕竟以后如果用的人多了
> 到时候给你聊些不好的东西咋办

要守住的三件事（都很容易悄悄坏掉）：

1. **只停那一个 chat**：不能顺手把别人也停了；
2. **停了就真的不回**：消息进来直接丢弃（连"我在听"都不发），而且要留痕；
3. **到期自动恢复**：不需要定时任务，也不能因为"时间格式写错"就永远封着。

## 跑法

    python verify_mute.py
"""

from __future__ import annotations

import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

_passed = 0
_failed = 0
_failures: list[str] = []

RESULT_MARKER = "SCML-VERIFY"

_INJECTIONS = {
    "mute_ignored": lambda: _inject_mute_ignored(),
    "mute_all_chats": lambda: _inject_mute_all(),
}


def _inject_mute_ignored() -> None:
    """把停服判断改成永远 False → 被停的会话照样收到回复。"""
    from service import dispatch

    dispatch._chat_muted = lambda chat_id: False


def _inject_mute_all() -> None:
    """把停服判断改成永远 True → 一个人的问题把所有人都停了。"""
    from service import dispatch

    dispatch._chat_muted = lambda chat_id: True


def check(name: str, ok: bool, detail: str = "") -> None:
    global _passed, _failed
    if ok:
        _passed += 1
        print(f"  [OK]   {name}")
    else:
        _failed += 1
        _failures.append(name)
        print(f"  [FAIL] {name}  {detail}")


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def main() -> int:
    from service import mute as mute_mod

    tmp = Path(tempfile.mkdtemp(prefix="scml_mute_"))
    path = tmp / "service_mute.json"
    chat = "c2c:AAA"
    other = "c2c:BBB"

    # ------------------------------------------------------------ 1
    section("1. 增删查：只影响那一个会话")
    check("★ 一开始谁都没被停", mute_mod.is_muted(chat, path=path) is False)
    mute_mod.mute(chat, reason="辱骂", path=path)
    check("★★ 停掉之后它被停", mute_mod.is_muted(chat, path=path) is True)
    check("★★ 别人不受影响", mute_mod.is_muted(other, path=path) is False)
    listed = mute_mod.list_muted(path=path)
    check("★ 列表里能看到它，并带着理由", chat in listed
          and listed[chat].get("reason") == "辱骂", str(listed))
    check("★★ 恢复之后立刻可用", mute_mod.unmute(chat, path=path) is True
          and mute_mod.is_muted(chat, path=path) is False)
    check("★ 恢复一个本来就没停的 → 返回 False（不假装成功）",
          mute_mod.unmute(other, path=path) is False)

    # ------------------------------------------------------------ 2
    section("2. 到期自动恢复（不依赖定时任务）")
    past = (datetime.now() - timedelta(minutes=1)).isoformat(timespec="seconds")
    mute_mod.mute(chat, reason="临时", until=past, path=path)
    check("★★ 过期时间在过去 → 已经不算停服", mute_mod.is_muted(chat, path=path) is False)
    check("★ 过期的不出现在列表里", chat not in mute_mod.list_muted(path=path),
          str(mute_mod.list_muted(path=path)))
    future = (datetime.now() + timedelta(days=1)).isoformat(timespec="seconds")
    mute_mod.mute(chat, reason="临时", until=future, path=path)
    check("★★ 未到期 → 仍然停着", mute_mod.is_muted(chat, path=path) is True)
    mute_mod.unmute(chat, path=path)

    # ------------------------------------------------------------ 3
    section("3. ★★ 接进调度器：被停的会话消息直接丢弃")
    from service.dispatch import ChatDispatcher

    handled: list[str] = []

    class _Msg:
        def __init__(self, chat_id: str) -> None:
            self.chat_id = chat_id
            self.text = "在吗"

    mute_mod.mute(chat, reason="测试", path=path)
    import config

    saved = getattr(config, "DATA_DIR", None)
    dispatcher = ChatDispatcher(lambda m: handled.append(m.chat_id), workers=1)
    try:
        # 让 `_chat_muted` 读我们这份临时文件
        original = mute_mod.is_muted
        mute_mod.is_muted = lambda cid, **kw: original(cid, path=path)  # type: ignore[assignment]
        accepted = dispatcher.submit(_Msg(chat))
        time.sleep(0.2)
        check("★★ 被停的会话：submit 直接拒掉", accepted is False, str(accepted))
        check("★★ 被停的会话：一句都没回（handler 没被调用）",
              handled == [], str(handled))
        accepted_other = dispatcher.submit(_Msg(other))
        time.sleep(0.3)
        check("★★ 别人的消息照常处理", accepted_other is True and handled == [other],
              f"{accepted_other} / {handled}")
    finally:
        mute_mod.is_muted = original  # type: ignore[assignment]
        dispatcher.close(timeout=2.0)
        if saved is not None:
            config.DATA_DIR = saved

    print(f"\n{'=' * 46}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("失败明细：")
        for name in _failures:
            print(f"  - {name}")
    print(f"{RESULT_MARKER} passed={_passed} failed={_failed}")
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    import os

    injection = os.environ.get("SCML_INJECT")
    if injection:
        _INJECTIONS[injection]()
    sys.exit(main())
