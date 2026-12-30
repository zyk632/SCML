"""打包层验收：多人并发 / 同会话顺序 / 排空 / 状态文件。

## 这个批次防什么

打包层的错**不会崩**，而是"用起来难受"：

- **一个慢回答卡住所有人**（单 worker 串行）—— 3~4 个测试人员同时说话时最明显
- **同一个会话的消息乱序**（多 worker 抢同一 chat）—— 回复和提问对不上
- **停机时丢消息**（先关线程再排空）
- **状态文件不是原子写**（`service_ctl status` 读到半个 JSON）
- **控制命令重复执行**（`reload` 文件没删，服务反复重启）

## 跑法

    python verify_service.py
"""

from __future__ import annotations

import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

_passed = 0
_failed = 0
_failures: list[str] = []

_INJECTIONS = {
    "serial_dispatch": lambda: _inject_serial_dispatch(),
    "no_per_chat_serial": lambda: _inject_no_per_chat_serial(),
    "no_drain": lambda: _inject_no_drain(),
    "silent_drop": lambda: _inject_silent_drop(),
    "no_split": lambda: _inject_no_split(),
    "no_idle_consolidation": lambda: _inject_no_idle_consolidation(),
}


def _inject_serial_dispatch() -> None:
    """强制只有一个 worker（回到"一个人慢、所有人等"）。"""
    from service.dispatch import ChatDispatcher

    original = ChatDispatcher.__init__

    def patched(self, *args, **kwargs):
        kwargs["workers"] = 1
        original(self, *args, **kwargs)

    ChatDispatcher.__init__ = patched


def _inject_no_per_chat_serial() -> None:
    """同会话也并发启动（不管 `_active`）。"""
    from service.dispatch import ChatDispatcher

    def patched(self, chat_id):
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

    ChatDispatcher._start_next_locked = patched


def _inject_no_drain() -> None:
    """close() 不等在途任务，直接返回。"""
    from service.dispatch import ChatDispatcher

    ChatDispatcher.close = lambda self, timeout=15.0: True


def _inject_silent_drop() -> None:
    """队列满时静默丢弃（不计数、不告警）。"""
    from service.dispatch import ChatDispatcher

    original = ChatDispatcher.submit

    def patched(self, incoming):
        chat_id = str(getattr(incoming, "chat_id", "") or "")
        with self._lock:
            queue = self._pending.setdefault(chat_id, __import__("collections").deque())
            if len(queue) >= self._max_pending:
                return False
            queue.append(incoming)
            self._submitted += 1
            self._start_next_locked(chat_id)
        return True

    ChatDispatcher.submit = patched


def _inject_no_split() -> None:
    """不拆气泡（一整段塞进一个气泡）。"""
    import im_adapter

    im_adapter.split_bubbles = lambda text, max_bubbles=3: [text]


def _inject_no_idle_consolidation() -> None:
    """定时巩固永远不跑（服务挂着也不长 L2）。"""
    from im_adapter import MindAdapter

    MindAdapter.consolidate_idle = lambda self, *, max_idle_s, now=None: []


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


@dataclass
class Msg:
    text: str
    chat_id: str
    message_id: str = "m"


def main() -> int:
    if _INJECTED:
        print(f"（故障注入已生效：{_INJECTED} —— 本次理应报错）")

    import config
    from service.dispatch import ChatDispatcher

    # ------------------------------------------------------------ 1
    section("1. ★★ 同一个会话：严格按顺序处理（不能乱序）")
    order: list[str] = []

    def ordered_handler(incoming: Msg) -> None:
        # A1 故意慢一点：如果并发，A2 会先完成，顺序就露馅了。
        time.sleep(0.10 if incoming.text == "A1" else 0.01)
        order.append(incoming.text)

    dispatcher = ChatDispatcher(ordered_handler, workers=4, log=lambda *_: None)
    for text in ("A1", "A2", "A3"):
        dispatcher.submit(Msg(text, "chat-A"))
    drained = dispatcher.wait_idle(timeout=5.0)
    check("★ 三条都处理完了", drained and len(order) == 3, f"实际 {order}")
    check("★★★ 顺序必须是 A1 → A2 → A3", order == ["A1", "A2", "A3"], f"实际 {order}")
    dispatcher.close(timeout=5.0)

    # ------------------------------------------------------------ 2
    section("2. ★★★ 不同会话：4 个人同时说话不能互相等")
    def slow_handler(incoming: Msg) -> None:
        time.sleep(0.25)

    parallel = ChatDispatcher(slow_handler, workers=4, log=lambda *_: None)
    started = time.time()
    for idx in range(4):
        parallel.submit(Msg("hi", f"chat-{idx}"))
    parallel.wait_idle(timeout=5.0)
    parallel_elapsed = time.time() - started
    parallel.close(timeout=5.0)
    check("★★★ 4 个会话并发 ≈ 0.25 秒（不是 1 秒）",
          parallel_elapsed < 0.75, f"实际 {parallel_elapsed:.2f}s")

    serial = ChatDispatcher(slow_handler, workers=1, log=lambda *_: None)
    started = time.time()
    for idx in range(4):
        serial.submit(Msg("hi", f"chat-{idx}"))
    serial.wait_idle(timeout=5.0)
    serial_elapsed = time.time() - started
    serial.close(timeout=5.0)
    check("★ 对照：单 worker 是 4×0.25 ≈ 1 秒",
          serial_elapsed >= 0.9, f"实际 {serial_elapsed:.2f}s")
    check("★★ 并发确实比串行快（这就是 3~4 人可用的依据）",
          parallel_elapsed < serial_elapsed * 0.6,
          f"并发 {parallel_elapsed:.2f}s vs 串行 {serial_elapsed:.2f}s")

    # ------------------------------------------------------------ 3
    section("3. ★ 待办上限：同一个人刷屏时丢弃并留痕（不静默）")
    gate = threading.Event()
    logs: list[str] = []

    def blocking_handler(incoming: Msg) -> None:
        gate.wait(5.0)

    limited = ChatDispatcher(
        blocking_handler, workers=1, max_pending_per_chat=2, log=logs.append
    )
    accepted = [limited.submit(Msg(f"m{i}", "chat-X")) for i in range(4)]
    stats = limited.stats()
    check("★ 第 4 条被拒（1 条在跑 + 2 条待办 = 上限）",
          accepted == [True, True, True, False], str(accepted))
    check("★★ 丢弃要计数", stats["dropped"] == 1, str(stats))
    check("★★ 丢弃要告警（不静默）",
          any("待办已满" in line for line in logs), str(logs))
    gate.set()
    limited.close(timeout=5.0)

    # ------------------------------------------------------------ 4
    section("4. ★★ 停机：先排空再关（不能丢正在处理的消息）")
    handled: list[str] = []

    def drain_handler(incoming: Msg) -> None:
        time.sleep(0.1)
        handled.append(incoming.text)

    draining = ChatDispatcher(drain_handler, workers=4, log=lambda *_: None)
    for idx in range(3):
        draining.submit(Msg(f"d{idx}", "chat-D"))
    ok = draining.close(timeout=5.0)
    check("★ close 报告排空成功", ok is True)
    check("★★ 3 条都在关闭前处理完了", len(handled) == 3, f"实际 {handled}")

    # ------------------------------------------------------------ 4b
    section("4b. ★★ 输出分段：一个气泡一句话（2026-10-19 首测反馈）")
    from im_adapter import MindAdapter, split_bubbles

    check("两段 → 两个气泡",
          split_bubbles("在\n\n蹭饭的来了，有饭吗") == ["在", "蹭饭的来了，有饭吗"],
          str(split_bubbles("在\n\n蹭饭的来了，有饭吗")))
    three = split_bubbles("第一段\n\n第二段\n\n第三段", max_bubbles=3)
    check("三段 → 三个气泡", three == ["第一段", "第二段", "第三段"], str(three))
    merged = split_bubbles("a\n\nb\n\nc\n\nd", max_bubbles=2)
    check("超过上限时合并剩下的（不丢内容）",
          len(merged) == 2 and "c" in merged[-1] and "d" in merged[-1], str(merged))
    code = "看这个：\n```python\nprint(1)\nprint(2)\n```"
    check("代码块一律不拆（拆了就没法看）", split_bubbles(code) == [code], str(split_bubbles(code)))
    check("空文本 → 空列表", split_bubbles("   ") == [])
    long_para = "这是第一句话。这是第二句话。这是第三句话。"
    check("长段落按中文句号再拆",
          len(split_bubbles(long_para, max_bubbles=3)) >= 2,
          str(split_bubbles(long_para, max_bubbles=3)))

    class SplitPlatform:
        name = "fake-split"
        supports_cq_code = False
        supports_emote_message = False
        split_bubbles = True

        def __init__(self) -> None:
            self.sent: list[tuple[str, str, str]] = []

        def send_text(self, chat_id: str, text: str, reply_to: str = "") -> str:
            self.sent.append((chat_id, text, reply_to))
            return f"m{len(self.sent)}"

        def update_card(self, chat_id, card, reply_to=""):
            return None

    split_adapter = MindAdapter.__new__(MindAdapter)
    split_adapter.platform = SplitPlatform()
    split_adapter.log = lambda *_: None
    old_gap = config.MESSAGE_BUBBLE_GAP_S
    config.MESSAGE_BUBBLE_GAP_S = 0.0
    try:
        split_adapter._send_reply("c2c:U1", "第一句\n\n第二句\n\n第三句", "M1")
    finally:
        config.MESSAGE_BUBBLE_GAP_S = old_gap
    sent = split_adapter.platform.sent
    check("★★ 适配器把三段拆成三条发送", len(sent) == 3, str(sent))
    check("★ 每条都带同一个 reply_to（都是被动回复）",
          all(reply_to == "M1" for _, _, reply_to in sent), str(sent))

    # ------------------------------------------------------------ 5
    section("5. ★★ 运行时：平台 → 调度器 → 适配器 → 记忆层")
    import config
    from embedding import MockEmbedder
    from llm import MockClient
    from service.runtime import BotRuntime

    class FakePlatform:
        name = "fake"
        supports_cq_code = False
        supports_emote_message = False

        def __init__(self) -> None:
            self.sent: list[tuple[str, str]] = []
            self.callback = None
            self.started = False

        def start(self, on_message) -> None:
            self.callback = on_message
            self.started = True

        def stop(self) -> None:
            self.started = False

        def send_text(self, chat_id: str, text: str, reply_to: str = "") -> str:
            self.sent.append((chat_id, text))
            return "mid"

        def update_card(self, chat_id, card, reply_to=""):
            return None

    old_flag = config.MESSAGE_MODEL_ENABLED
    config.MESSAGE_MODEL_ENABLED = False  # 测试不写话题线，免得碰生产数据目录
    old_share_5 = config.SHARE_BUFFER_ENABLED
    config.SHARE_BUFFER_ENABLED = False   # 个人版运行时现在也接分享缓冲；本测试只验同步回复
    try:
        with tempfile.TemporaryDirectory() as tmp:
            platform = FakePlatform()
            runtime = BotRuntime(
                platform=platform,
                db_path=Path(tmp) / "store.db",
                llm=MockClient(),
                embedder=MockEmbedder(),
                log=lambda *_: None,
                workers=2,
            )
            runtime.start()
            check("★ 平台已启动且拿到回调", platform.started and platform.callback is not None)

            platform.callback(Msg("在吗", "c2c:U1", "M1"))
            platform.callback(Msg("第二句", "c2c:U1", "M2"))
            drained = runtime.dispatcher.wait_idle(timeout=10.0)
            check("★ 消息被处理完", drained)
            check("★★ 回复发回原会话", len(platform.sent) == 2, str(platform.sent))
            check("★★ 回复内容非空", all(text for _, text in platform.sent))

            report = runtime.stop(consolidate_timeout=10.0)
            check("★★ 停机报告：排空成功", report.get("drained") is True, str(report))
            check("★ 停机报告：执行了会话收尾（不是跳过）",
                  str(report.get("consolidation")) not in {"未执行", "None"}, str(report))
            check("★ 停止后平台已关闭", platform.started is False)

        # 个人版（单库）也要接上消息模型：否则默认模式会少掉「会话内逻辑链」。
        with tempfile.TemporaryDirectory() as tmp:
            platform2 = FakePlatform()
            runtime2 = BotRuntime(
                platform=platform2,
                db_path=Path(tmp) / "store.db",
                llm=MockClient(),
                embedder=MockEmbedder(),
                log=lambda *_: None,
                workers=2,
                message_model_enabled=True,
            )
            check("★★ 个人版（单库）也接了消息模型：mind 和 adapter 共用同一个 message_store",
                  runtime2.adapter.messages is not None
                  and runtime2.mind.message_store is runtime2.adapter.messages,
                  "mind.message_store 没接上（单库路径漏接线）")
            runtime2.stop(consolidate_timeout=5)
    finally:
        config.MESSAGE_MODEL_ENABLED = old_flag
        config.SHARE_BUFFER_ENABLED = old_share_5

    # ------------------------------------------------------------ 5b
    section("5b. ★★ 按 QQ 会话分库（测试人员数据不混）")
    from service.tenants import TenantRouter, tenant_name

    check("单聊租户名是 c2c_<openid>", tenant_name("c2c:ABC") == "c2c_ABC")
    check("群聊租户名是 group_<gid>", tenant_name("group:G1") == "group_G1")
    check("非法字符被过滤（防路径穿越）",
          "/" not in tenant_name("c2c:../../etc") and "\\" not in tenant_name("c2c:../../etc"))

    old_share_buffer = config.SHARE_BUFFER_ENABLED
    config.SHARE_BUFFER_ENABLED = False  # 本测试验证分发，不验证缓冲时序

    with tempfile.TemporaryDirectory() as tmp:
        platform = FakePlatform()
        # ⚠️ 登记表（UserRegistry）走 config.DATA_DIR，不是 router 的 data_root。
        #    不把它指到临时目录，这个用例会往**真实** data/admin.db 里写 c2c:U1/U2
        #    （2026-11-01 在控制台看到凭空多出两个用户才发现）。
        _old_data_dir = config.DATA_DIR
        config.DATA_DIR = Path(tmp) / "data"
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        router = TenantRouter(
            platform=platform, data_root=Path(tmp),
            llm=MockClient(), embedder=MockEmbedder(), log=lambda *_: None,
            workers=2, message_model_enabled=False,
            aliases={"c2c:ALIAS": "default"},
        )
        router.start()
        platform.callback(Msg("你好", "c2c:U1", "M1"))
        platform.callback(Msg("你好", "c2c:U2", "M2"))
        check("两条消息处理完", router.dispatcher.wait_idle(timeout=10.0))
        check("★ 两个 QQ 号各建一个独立库",
              (Path(tmp) / "c2c_U1" / "store.db").is_file()
              and (Path(tmp) / "c2c_U2" / "store.db").is_file(),
              str(list(Path(tmp).iterdir())))
        check("★★ 两个租户（数据不混）", router.stats()["tenant_count"] == 2,
              str(router.stats()))
        check("★ 回复分别发回各自会话", len(platform.sent) == 2, str(platform.sent))
        check("★ 别名能把某个 openid 指到已有租户",
              router._tenant_for("c2c:ALIAS") == "default")
        report = router.stop(consolidate_timeout=10.0)
        check("★★ 停机时所有租户都收尾", report.get("drained") is True, str(report))
        config.DATA_DIR = _old_data_dir
    config.SHARE_BUFFER_ENABLED = old_share_buffer

    # ------------------------------------------------------------ 6
    section("6. ★ 状态文件：原子写 / 读得回来 / 版本号")
    from service.status import StatusFile, git_commit

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "service" / "status.json"
        status = StatusFile(path)
        status.write(state="running", user="alice", stats={"workers": 4})
        loaded = status.read()
        check("★ 状态能读回来", loaded.get("state") == "running" and loaded.get("user") == "alice")
        check("★ 自动带 pid", isinstance(loaded.get("pid"), int))
        check("★ 自动带更新时间", bool(loaded.get("updated_at")))
        check("★ 不留下半截临时文件",
              not list((Path(tmp) / "service").glob("*.tmp")))

        # 2026-10-20 真机事故：两个进程写同一个 status.json.tmp，
        # 一个 PermissionError 把服务打死。现在临时名带 pid+时间戳，并发也不撞。
        errors: list[int] = []

        def _write_status(index: int) -> None:
            ok = status.write(state="running", sequence=index)
            if not ok:
                errors.append(index)

        writers = [threading.Thread(target=_write_status, args=(i,)) for i in range(6)]
        for writer in writers:
            writer.start()
        for writer in writers:
            writer.join(timeout=5)
        check("★★ 多线程同时写状态不冲突、不抛", not errors, str(errors))
        check("★ 并发写后状态仍然可读", status.read().get("state") == "running")
        check("★ 并发写没有留下 tmp",
              not list((Path(tmp) / "service").glob("*.tmp")))

    commit = git_commit(Path(__file__).resolve().parent)
    check("★ 能从 .git 读出提交号（不调子进程）",
          commit == "unknown" or len(commit) == 12, commit)

    # ------------------------------------------------------------ 7
    section("7. ★ 控制文件：读一次就删（防 reload 反复执行）")
    from run_service import _clear_stale_control, _read_control

    with tempfile.TemporaryDirectory() as tmp:
        control = Path(tmp) / "control"
        control.write_text("reload", encoding="utf-8")
        check("★ 读到 reload", _read_control(control) == "reload")
        check("★★ 读完就删（不会重复触发）", not control.exists())
        check("★ 没有文件时返回空", _read_control(control) == "")
        control.write_text("stop", encoding="utf-8")
        check("★★ 启动时清掉残留 stop（否则一起来就秒退）",
              _clear_stale_control(control) is True and not control.exists())
        check("★ 没有残留时不报错", _clear_stale_control(control) is False)

    # ------------------------------------------------------------ 8
    section("8. ★★ 定时巩固：只巩固空闲会话（T2.8）")
    from im_adapter import MindAdapter
    from service.scheduler import IdleConsolidator

    class IdleMind:
        def __init__(self) -> None:
            self.ended: list[str] = []
            self.fail = False

        def answer(self, text, *, session_id, history=None, recall_top_k=None):
            raise AssertionError("定时巩固不该调 answer")

        def on_session_end(self, *, session_id):
            self.ended.append(session_id)
            if self.fail:
                raise RuntimeError("injected failure")
            return {"ok": True}

    class IdlePlatform:
        name = "fake-idle"
        supports_cq_code = False
        supports_emote_message = False
        split_bubbles = False
        supports_side_chat = False

        def send_text(self, chat_id, text, reply_to=""):
            return "mid"

        def update_card(self, chat_id, card, reply_to=""):
            return None

    idle_mind = IdleMind()
    idle_adapter = MindAdapter(
        idle_mind, IdlePlatform(), log=lambda *_: None,
        message_model_enabled=False, media_enabled=False,
    )
    old_state = idle_adapter.sessions.get("c2c:OLD")
    old_state.last_active_at = time.time() - 3600
    results = idle_adapter.consolidate_idle(max_idle_s=60)
    check("★★ 空闲会话被巩固", len(results) == 1 and len(idle_mind.ended) == 1,
          f"results={results} ended={idle_mind.ended}")

    active_state = idle_adapter.sessions.get("c2c:ACTIVE")
    active_state.last_active_at = time.time()
    before = len(idle_mind.ended)
    idle_adapter.consolidate_idle(max_idle_s=60)
    check("★★ 正在说话的会话**不**被巩固",
          len(idle_mind.ended) == before, str(idle_mind.ended))

    idle_mind.fail = True
    fail_state = idle_adapter.sessions.get("c2c:FAIL")
    fail_state.last_active_at = time.time() - 3600
    failed = idle_adapter.consolidate_idle(max_idle_s=60)
    check("★ 巩固失败不抛异常（调度线程不能被带崩）",
          len(failed) == 1 and "error" in failed[0]["result"], str(failed))

    class FakeAdapter:
        def __init__(self) -> None:
            self.calls = 0

        def consolidate_idle(self, *, max_idle_s):
            self.calls += 1
            return [{"chat_id": f"c{self.calls}"}]

    fake = FakeAdapter()
    scheduler = IdleConsolidator(fake, interval_s=60, idle_s=60, log=lambda *_: None)
    check("★ 调度器 tick 会调用 adapter", len(scheduler.tick()) == 1 and fake.calls == 1)
    scheduler.start()
    scheduler.stop()
    check("★ 调度线程能启动并干净停止", scheduler._thread is None)

    # ------------------------------------------------------------ 9
    section("9. 开源个人版：默认单库（多用户必须显式 --multi-user）")
    from run_service import build_parser

    parser = build_parser()
    check("★★ 不传参数 → 默认个人版（单库）", parser.parse_args([]).single_user is True)
    check("★ 显式 --multi-user 才按会话分库",
          parser.parse_args(["--multi-user"]).single_user is False)
    check("★ 旧参数 --single-user 仍可用",
          parser.parse_args(["--single-user"]).single_user is True)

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
