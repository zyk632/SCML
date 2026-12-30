"""回答质量验收：去"模型味"口头禅 + 失败必须有回声（2026-11-03）。

## 这一批防什么

1. **模型口头禅漏到用户面前**："这个我认 / 账还挂着 / 我不拦你 / 说白了"——
   用户原话："我之前用 ds 写小说的时候天天这么回复我"；
2. **回答失败就沉默**：2026-11-03 17:16 一次工具轮次里连续三次 60 秒超时
   （共 180 秒），分享缓冲那条路径**只写日志不发兜底**，用户以为
   "机器人有情绪不想理我"；
3. **提示词又退回去**：禁用清单和"指代不明先问"必须真的在模板里。

## 跑法

    python verify_answer_quality.py
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

_passed = 0
_failed = 0
_failures: list[str] = []

RESULT_MARKER = "SCML-VERIFY"

_INJECTIONS = {
    "tics_kept": lambda: _inject_tics_kept(),
    "silent_on_failure": lambda: _inject_silent_on_failure(),
}


def _inject_tics_kept() -> None:
    """过滤器失效：口头禅原样发出去。"""
    import agent.graph as graph_mod
    import agent.style_guard as guard_mod

    guard_mod.strip_tics = lambda text: (text, [])
    graph_mod.strip_tics = guard_mod.strip_tics


def _inject_silent_on_failure() -> None:
    """失败时沉默：兜底文案变成空串。"""
    import im_adapter as im

    original = im.MindAdapter.__init__

    def patched(self, *args, **kwargs):
        kwargs["error_reply"] = ""
        return original(self, *args, **kwargs)

    im.MindAdapter.__init__ = patched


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
    tmp = Path(tempfile.mkdtemp(prefix="scml_quality_"))

    from agent.prompts import FAILURE_REPLY, RESPOND_SYSTEM_TEMPLATE
    from agent.style_guard import strip_tics

    # ------------------------------------------------------------ 1
    section("1. ★★ 用户点名的口头禅必须删掉")
    cases = {
        "这个我认，不过话说回来，他也不是全错。": ("这个我认", "话说回来"),
        "账还挂着呢，你别当我忘了。": ("账还挂着",),
        "我不拦你，你想去就去。": ("我不拦你",),
        "说白了，你就是不想去。": ("说白了",),
    }
    for text, expected in cases.items():
        cleaned, removed = strip_tics(text)
        check(f"★★ 删掉 {expected[0]}",
              all(item in removed for item in expected) and all(item not in cleaned for item in expected),
              f"{cleaned!r} / {removed}")

    # ------------------------------------------------------------ 2
    section("2. ★★ 不能误伤正常表达")
    keep = "我认识到这样不对，会改。"
    cleaned, removed = strip_tics(keep)
    check("★★ 「我认识到」不算口头禅", cleaned == keep and not removed, f"{cleaned!r}")
    normal = "他这话说得挺狠，不过也有道理。"
    cleaned, removed = strip_tics(normal)
    check("★ 普通句子一个字不改", cleaned == normal and not removed, cleaned)

    # ------------------------------------------------------------ 3
    section("3. ★★ 删完要清标点，且不能删成空")
    cleaned, _ = strip_tics("这个我认，不过话说回来，他也不是全错。")
    check("★★ 句首不残留逗号", not cleaned.startswith(("，", ",")), cleaned)
    check("★ 不出现连续逗号", "，，" not in cleaned and ",," not in cleaned, cleaned)
    only_tic, removed = strip_tics("我认。")
    check("★★ 整条都是套话 → 交给调用方兜底",
          only_tic == "" and "我认" in removed, f"{only_tic!r} / {removed}")

    # ------------------------------------------------------------ 4
    section("4. ★★ 提示词里也要禁（不能只靠后处理）")
    check("★★ 模板里有禁用清单", "这个我认" in RESPOND_SYSTEM_TEMPLATE, "")
    check("★★ 模板里有「指代不明先问」", "指代不明先问" in RESPOND_SYSTEM_TEMPLATE, "")
    check("★★ 模板里有「不替对方定性」", "不替对方定性" in RESPOND_SYSTEM_TEMPLATE, "")

    # ------------------------------------------------------------ 5
    section("5. ★★ 生成之后真的被过滤（graph 层）")
    from agent.graph import Nodes
    from llm import LLMResponse

    class FakeLLM:
        name = "fake"

        def __init__(self, text: str) -> None:
            self.text = text

        def chat(self, messages, **kwargs):  # noqa: ANN001
            return LLMResponse(content=self.text, model="fake", backend="fake")

    nodes = Nodes(None, None, FakeLLM("这个我认，不过话说回来，他也不是全错。"))
    out = nodes.respond({"user_text": "你觉得呢", "messages": [], "metrics": {}})
    check("★★ 回复里没有口头禅", "这个我认" not in out["reply"], out["reply"])
    check("★★ 删了什么记进 metrics", bool((out.get("metrics") or {}).get("style_tics")),
          str((out.get("metrics") or {}).get("style_tics")))

    nodes2 = Nodes(None, None, FakeLLM("我认。"))
    out2 = nodes2.respond({"user_text": "嗯", "messages": [], "metrics": {}})
    check("★★ 整条都是套话时兜底一句，而不是空",
          bool(out2["reply"].strip()) and "我认" not in out2["reply"], out2["reply"])

    # ------------------------------------------------------------ 6
    section("6. ★★ 回答失败必须有回声（分享缓冲那条路径）")
    import config
    from im_adapter import MindAdapter
    from store.message_store import MessageStore

    class FakePlatform:
        def __init__(self) -> None:
            self.sent: list[str] = []

        def send_text(self, chat_id, text, reply_to=""):  # noqa: ANN001
            self.sent.append(text)
            return f"out-{len(self.sent)}"

    class BoomMind:
        def answer(self, text, session_id=None, history=None, **kwargs):  # noqa: ANN001
            raise TimeoutError("read operation timed out")

    platform = FakePlatform()
    adapter = MindAdapter(BoomMind(), platform, log=lambda *_: None,
                          message_store=MessageStore(tmp / "share.db"),
                          share_buffer_enabled=True)
    adapter._share_buffers["c9"] = {          # 直接摆一个待合并的缓冲
        "texts": ["这是第一张", "这是第二张"],
        "message_id": "m9",
        "thread_id": None,
        "started_at": 0.0,
        "quote": False,
    }
    adapter._flush_share("c9")
    check("★★ 合并回答失败也要发一句话", bool(platform.sent), str(platform.sent)[:120])
    if platform.sent:
        check("★★ 发出去的是兜底文案", platform.sent[-1].strip() != "", platform.sent[-1])

    # ------------------------------------------------------------ 7
    section("7. ★★ 兜底文案本身要像人话")
    check("★★ 非空", bool(FAILURE_REPLY.strip()), FAILURE_REPLY)
    check("★ 不写「记忆层」这种内部词", "记忆层" not in FAILURE_REPLY, FAILURE_REPLY)
    adapter_default = MindAdapter(MagicMock(), FakePlatform(), log=lambda *_: None)
    check("★★ adapter 的默认兜底就是它", adapter_default.error_reply == FAILURE_REPLY,
          adapter_default.error_reply)

    # ------------------------------------------------------------ 8
    section("8. ★★ 整轮回答有预算（别让用户等 3 分钟）")
    check("★★ ANSWER_DEADLINE_S 存在且合理",
          0 < float(config.ANSWER_DEADLINE_S) <= 180, str(config.ANSWER_DEADLINE_S))
    source = (Path(__file__).resolve().parent / "agent" / "graph.py").read_text(encoding="utf-8")
    check("★★ 工具轮次里真的检查了 deadline",
          "ANSWER_DEADLINE_S" in source and "time.monotonic() > deadline" in source, "")

    print(f"\n{'=' * 46}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("失败明细：")
        for name in _failures:
            print(f"  - {name}")
    print(f"{RESULT_MARKER} passed={_passed} failed={_failed}")
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    injection = os.environ.get("SCML_INJECT")
    if injection:
        _INJECTIONS[injection]()
    sys.exit(main())
