"""主动消息验收（2026-11-02）。

## 这一批防什么

主动消息最容易出的不是"不发"，而是**乱发**：

1. **关着还发**（用户以为关了，半夜收到消息）；
2. **忙的时候还发**（人家说"我在忙"，30 分钟后又来）；
3. **整点发**（23:00 / 23:05 这种一眼假）；
4. **静默时段发**（23:30–09:00 里冒出来）；
5. **没被回还连发**（一天三条，拉黑）；
6. **重启一次就忘了排期**（或者重启后补发一串）。

## 跑法

    python verify_proactive.py
"""

from __future__ import annotations

import json
import os
import random
import sys
import tempfile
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
    "busy_ignored": lambda: _inject_busy_ignored(),
    "quiet_sends": lambda: _inject_quiet_sends(),
}


def _inject_busy_ignored() -> None:
    """"忙"不生效：用户说了在忙，偏移照样按普通算。"""
    import scheduler.proactive as mod

    original = mod.sample_offset

    def patched(cfg, *, busy, rng):
        return original(cfg, busy=False, rng=rng)

    mod.sample_offset = patched


def _inject_quiet_sends() -> None:
    """静默时段失效：半夜照样发。"""
    import scheduler.proactive as mod

    mod.in_quiet = lambda moment, cfg: False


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
    import config

    tmp = Path(tempfile.mkdtemp(prefix="scml_proactive_"))
    config.DATA_DIR = tmp / "data"
    (tmp / "data").mkdir(parents=True, exist_ok=True)

    import scheduler.proactive as P
    from store.proactive_store import DEFAULTS, ProactiveStore

    store = ProactiveStore()
    cfg = store.typed_config()

    # ------------------------------------------------------------ 1
    section("1. ★★ 默认关闭：不开就什么都不排、不发")
    check("★★ enabled 默认 false", cfg["enabled"] is False, str(cfg["enabled"]))
    check("★★ 默认值齐全（含静默与上限）",
          cfg["quiet_start"] == "23:30" and cfg["daily_cap"] == 2
          and cfg["offset_min"] == 30 and cfg["offset_max"] == 180,
          f"{cfg['quiet_start']}/{cfg['daily_cap']}/{cfg['offset_min']}-{cfg['offset_max']}")

    state = P.on_user_message(store, "c2c:A", "今天好累啊",
                              now=datetime(2026, 11, 2, 22, 29), rng=random.Random(1))
    check("★★ 关着时不排期", state["next_due_at"] == "", state["next_due_at"])
    check("★★ 状态里写明原因", "总开关" in state["note"], state["note"])

    # ------------------------------------------------------------ 2
    section("2. ★★ 开启后：基准 + 偏移，且发车时刻不撞 5 的倍数")
    store.set_config("enabled", "true")
    rng = random.Random(2)
    base = datetime(2026, 11, 2, 14, 47)
    state = P.on_user_message(store, "c2c:A", "在吗", now=base, rng=rng)
    due = datetime.fromisoformat(state["next_due_at"])
    check("★★ 排出了下次发送时刻", bool(state["next_due_at"]), state["next_due_at"])
    check("★★ 发送时刻不在 5 的倍数上", due.minute % 5 != 0, str(due))
    check("★ 发送时刻晚于基准", due > base, f"{due} vs {base}")

    # 多跑几次确认"永远不撞整点"
    hits = 0
    for seed in range(200):
        moment = datetime(2026, 11, 2) + timedelta(minutes=seed * 7)
        planned = P.plan_next({"last_text": "随便说说"}, cfg, now=moment,
                              rng=random.Random(seed))
        planned_at = datetime.fromisoformat(planned["next_due_at"])
        if planned_at.minute % 5 == 0:
            hits += 1
    check("★★ 200 次排期里 0 次撞 5 的倍数", hits == 0, f"命中 {hits} 次")

    # ------------------------------------------------------------ 3
    section("3. ★★ 用户说在忙 → 偏移明显放大，且有「忙到几点」就用它兜底")
    normal = P.sample_offset(cfg, busy=False, rng=random.Random(3))
    busy_offset = P.sample_offset(cfg, busy=True, rng=random.Random(3))
    check("★★ 忙时偏移更大", busy_offset > normal, f"{normal:.0f} vs {busy_offset:.0f}")
    check("★★ 忙时至少 2 小时起", busy_offset >= 120, f"{busy_offset:.0f}")

    busy_state = P.on_user_message(
        store, "c2c:B", "我在忙，忙到九点", now=datetime(2026, 11, 2, 15, 10),
        rng=random.Random(4))
    check("★★ 识别为忙", "忙" in busy_state["note"], busy_state["note"])
    check("★★ 记下忙到什么时候", bool(busy_state["busy_until"]), busy_state["busy_until"])

    # ------------------------------------------------------------ 4
    section("4. ★★ 静默时段直接丢弃，不排到半夜")
    quiet_state = P.on_user_message(
        store, "c2c:C", "睡了吗", now=datetime(2026, 11, 2, 23, 10),
        rng=random.Random(5))
    check("★★ 半夜说的这句不排期", quiet_state["next_due_at"] == "",
          quiet_state["next_due_at"])
    check("★★ 记了一条 dropped_quiet",
          any(item["kind"] == "dropped_quiet" for item in store.list_events(chat_id="c2c:C")),
          str([item["kind"] for item in store.list_events(chat_id="c2c:C")]))
    check("★ 凌晨 03:00 算静默", P.in_quiet(datetime(2026, 11, 3, 3, 0), cfg) is True)
    check("★ 上午 10:00 不算静默", P.in_quiet(datetime(2026, 11, 3, 10, 0), cfg) is False)

    # ------------------------------------------------------------ 5
    section("5. ★★ 到点才发；没接发送通道时只记「会发」，不假装发过")
    armed = P.on_user_message(store, "c2c:D", "忙完了", now=datetime(2026, 11, 2, 10, 0),
                              rng=random.Random(6))
    due = datetime.fromisoformat(armed["next_due_at"])
    actions = P.tick(store, now=due - timedelta(minutes=5))
    check("★★ 没到点 → 什么都不做", actions == [], str(actions))
    actions = P.tick(store, now=due + timedelta(seconds=1), sender=None)
    check("★★ 到点但没接通道 → would_send",
          len(actions) == 1 and actions[0]["action"] == "would_send", str(actions)[:120])
    after = store.get_state("c2c:D")
    check("★★ 没有假装发过（不发计数、不写 last_send）",
          after["today_count"] == 0 and after["last_send_at"] == "",
          f"{after['today_count']}/{after['last_send_at']}")
    check("★★ 排期被清掉（不会反复触发）", after["next_due_at"] == "", after["next_due_at"])

    # ------------------------------------------------------------ 6
    section("6. ★★ 接了发送通道：只发一次，计数与未回复数都涨")
    sent: list[tuple[str, str]] = []
    armed = P.on_user_message(store, "c2c:E", "好", now=datetime(2026, 11, 2, 11, 0),
                              rng=random.Random(7))
    due = datetime.fromisoformat(armed["next_due_at"])
    P.tick(store, now=due + timedelta(seconds=1),
           sender=lambda chat, text: sent.append((chat, text)))
    check("★★ 真的发了一条", len(sent) == 1, str(sent))
    after = store.get_state("c2c:E")
    check("★★ today_count +1", after["today_count"] == 1, str(after["today_count"]))
    check("★★ unanswered +1（等回信）", after["unanswered"] == 1, str(after["unanswered"]))
    again = P.tick(store, now=due + timedelta(hours=2),
                   sender=lambda chat, text: sent.append((chat, text)))
    check("★★ 发过之后不再自动排下一次", again == [] and len(sent) == 1, str(again))

    # ------------------------------------------------------------ 7
    section("7. ★★ 上限 / 未回复冷却 / 连续未回复")
    capped = P.on_user_message(store, "c2c:F", "在吗", now=datetime(2026, 11, 3, 12, 0),
                               rng=random.Random(8))
    store.update_state("c2c:F", today_count=2, day="2026-11-03")
    decision = P.evaluate(store.get_state("c2c:F"),
                          store.typed_config(), now=datetime(2026, 11, 3, 23, 0))
    check("★★ 今日已达上限 → drop", decision["action"] == "drop"
          and "上限" in decision["reason"], str(decision))

    # 到点已经过了，才轮到"冷却"这条规则；否则 evaluate 会先返回 wait
    store.update_state("c2c:F", today_count=0, unanswered=1,
                       last_send_at="2026-11-03T10:00:00",
                       next_due_at="2026-11-03T12:30:00")
    decision = P.evaluate(store.get_state("c2c:F"),
                          store.typed_config(), now=datetime(2026, 11, 3, 13, 0))
    check("★★ 上次没被回 → 冷却期内不连发",
          decision["action"] == "drop" and "连发" in decision["reason"], str(decision))

    store.update_state("c2c:F", unanswered=2)
    decision = P.evaluate(store.get_state("c2c:F"),
                          store.typed_config(), now=datetime(2026, 11, 4, 20, 0))
    check("★★ 连续两次没回 → 停", decision["action"] == "drop"
          and "连续" in decision["reason"], str(decision))

    # ------------------------------------------------------------ 8
    section("8. ★★ 唤醒间隔：远场一小时，近场一分钟")
    soon = {"next_due_at": (datetime(2026, 11, 3, 10, 0, 30)).isoformat()}
    far = {"next_due_at": (datetime(2026, 11, 3, 14, 0)).isoformat()}
    now = datetime(2026, 11, 3, 10, 0)
    check("★★ 30 秒后到点 → 醒来间隔 ≤ 60 秒",
          P.next_wake_seconds(soon, now=now) <= 60, str(P.next_wake_seconds(soon, now=now)))
    check("★★ 4 小时后到点 → 最多 1 小时醒一次",
          0 < P.next_wake_seconds(far, now=now) <= 3600,
          str(P.next_wake_seconds(far, now=now)))

    # ------------------------------------------------------------ 9
    section("9. ★★ 配置继承：global 默认 → user 覆盖 → 可恢复继承")
    store.set_config("daily_cap", "5")
    resolved = store.raw_config()["daily_cap"]
    check("★★ global 覆盖生效", resolved["value"] == "5" and resolved["source"] == "global",
          str(resolved))
    store.set_config("daily_cap", "1", scope="user", owner_id="U012")
    resolved = store.raw_config(owner_id="U012")["daily_cap"]
    check("★★ user 覆盖优先", resolved["value"] == "1" and resolved["source"] == "user",
          str(resolved))
    other = store.raw_config(owner_id="U013")["daily_cap"]
    check("★★ 别的用户不受影响（仍是 global）",
          other["value"] == "5" and other["source"] == "global", str(other))
    store.clear_config("daily_cap", scope="user", owner_id="U012")
    resolved = store.raw_config(owner_id="U012")["daily_cap"]
    check("★★ 恢复继承后回到 global", resolved["source"] == "global"
          and resolved["value"] == "5", str(resolved))

    # ------------------------------------------------------------ 10
    section("10. ★★ 坏配置在写入时就炸（不让调度器拿脏值跑）")
    for bad_key, bad_value in (("daily_cap", "-1"), ("quiet_start", "25:99"),
                               ("enabled", "maybe"), ("offset_max", "abc")):
        failed = False
        try:
            store.set_config(bad_key, bad_value)
        except ValueError:
            failed = True
        check(f"★★ 拒绝 {bad_key}={bad_value}", failed)

    # ------------------------------------------------------------ 11
    section("11. ★★ 走统一执行器：改配置 / 取消排期都要有账")
    from service.ops import OpsRunner

    runner = OpsRunner(log=lambda *_: None)
    op = runner.submit("proactive.set", {"key": "daily_cap", "value": "3"}, reason="测试")
    check("★★ proactive.set 成功", op["status"] == "succeeded", str(op)[:120])
    check("★★ 台账里有 before/after", bool(op.get("after_json")), str(op.get("after_json"))[:80])
    cancelled = runner.submit("proactive.cancel", {"chat_id": "c2c:A"}, reason="用户说别找我")
    check("★★ proactive.cancel 成功", cancelled["status"] == "succeeded",
          str(cancelled)[:120])
    check("★★ 取消后没有排期", store.get_state("c2c:A")["next_due_at"] == "",
          store.get_state("c2c:A")["next_due_at"])
    paused = runner.submit("proactive.pause",
                           {"chat_id": "c2c:A", "until": "2026-12-01T00:00:00"},
                           reason="测试暂停")
    check("★★ proactive.pause 成功", paused["status"] == "succeeded", str(paused)[:100])

    # ------------------------------------------------------------ 12
    section("12. ★★ 接口：/proactive 返回配置来源与状态")
    from fastapi.testclient import TestClient

    from api.app import create_app

    client = TestClient(create_app())
    data = client.get("/api/v1/proactive").json()
    check("★★ 接口 200 且带 enabled", "enabled" in data, str(data)[:80])
    check("★★ 每个配置项都有来源",
          all(item.get("source") for item in data["config"]),
          str(data["config"][:2]))
    check("★★ 状态列表里有刚才那个会话",
          any(row["chat_id"] == "c2c:E" for row in data["states"]),
          str([row["chat_id"] for row in data["states"]]))
    check("★ 事件列表非空（能追溯）", len(data["events"]) > 0, str(len(data["events"])))

    # ------------------------------------------------------------ 13
    section("13. ★★ 运行时：钩子重排期，主循环只在到点时干活")
    from scheduler.loop import ProactiveLoop

    store.set_config("enabled", "true")
    loop = ProactiveLoop(store=store, sender=None)
    # 内容要显式给：真实内容生成在这个空库里会返回空串（"这次没得聊"），
    # 这一节测的是调度，不是文案。
    loop.content = lambda chat_id, state, cfg: "测试用的主动消息"
    loop.invalidate()
    loop.note_user_message("c2c:LOOP", "随便聊两句",
                           now=datetime(2026, 11, 3, 10, 0), owner_id="U012")
    loop_state = store.get_state("c2c:LOOP")
    check("★★ 钩子写进了排期", bool(loop_state and loop_state["next_due_at"]),
          str(loop_state))
    wake = loop.next_wakeout(now=datetime(2026, 11, 3, 10, 0))
    check("★★ 远场唤醒 ≤1 小时", 0 < wake <= 3600, str(wake))

    early = loop.maybe_tick(now=datetime(2026, 11, 3, 10, 0))
    # 前面几节留下的状态可能也到点了，这里只断言"这个会话没被碰"
    check("★★ 没到点不碰这个会话",
          all(item["chat_id"] != "c2c:LOOP" for item in early), str(early)[:160])
    check("★★ 也没给它发消息",
          all(chat != "c2c:LOOP" for chat, _text in sent), str(sent)[:120])

    due = datetime.fromisoformat(loop_state["next_due_at"]) + timedelta(seconds=1)
    sent.clear()
    loop.sender = lambda chat, text: sent.append((chat, text))
    ticked = loop.maybe_tick(now=due)
    check("★★ 到点发了一条", len(sent) == 1 and sent[0][0] == "c2c:LOOP", str(sent))
    check("★★ tick 有返回值（便于记日志）", bool(ticked), str(ticked)[:100])

    loop.invalidate()
    store.set_config("enabled", "false")
    sent.clear()
    quiet_loop = ProactiveLoop(store=store, sender=lambda c, t: sent.append((c, t)))
    disabled_state = quiet_loop.note_user_message(
        "c2c:OFF", "在吗", now=datetime(2026, 11, 3, 10, 0))
    check("★★ 关着时钩子不排期", disabled_state is None, str(disabled_state))
    check("★★ 关着时 tick 什么都不做",
          quiet_loop.maybe_tick(now=datetime(2026, 11, 3, 23, 0)) == [], "")
    check("★★ 关着时唤醒间隔是 5 分钟（只为看配置）",
          quiet_loop.next_wakeout(now=datetime(2026, 11, 3, 10, 0)) == 300.0,
          str(quiet_loop.next_wakeout(now=datetime(2026, 11, 3, 10, 0))))
    store.set_config("enabled", "true")

    # ------------------------------------------------------------ 14
    section("14. ★★ 内容：先挑线索，挑不到再寒暄，挑不到就不发")
    from agent.proactive_text import compose
    from store.condensed_store import CondensedStore
    from store.paths import tenant_db

    tenant_db_path = tenant_db("default")
    CondensedStore(tenant_db_path).add(
        "用户想学做饭，但每次都只做到一半", importance=0.9,
        status="provisional", condensed_id="p-food",
    )
    # 把它挪到 10 天前（久未提起）
    import sqlite3

    conn = sqlite3.connect(str(tenant_db_path))
    conn.execute("UPDATE condensed SET created_at = ? WHERE id = 'p-food'",
                 ("2026-10-24T10:00:00",))
    conn.commit()
    conn.close()

    line = compose(chat_id="c2c:T", db_path=tenant_db_path, store=store,
                   now=datetime(2026, 11, 3, 10, 0), rng=random.Random(1))
    check("★★ 久未提起的重要记忆会被提起来",
          "做饭" in line, line)
    check("★★ 长度不超过 60 字", len(line) <= 60, str(len(line)))

    # 寒暄要在一个"没有线索"的库里测，否则会先命中记忆线索
    empty_db = tenant_db("c2c_G")
    noon = compose(chat_id="c2c:G", db_path=empty_db, store=store,
                   now=datetime(2026, 11, 3, 12, 5), rng=random.Random(2))
    check("★★ 中午没有线索时用寒暄（吃了吗）",
          any(word in noon for word in ("吃", "午饭")), noon)
    empty = compose(chat_id="c2c:G", db_path=empty_db, store=store,
                    now=datetime(2026, 11, 3, 3, 0), rng=random.Random(3))
    check("★★ 凌晨没有线索 → 返回空串（这次不发）", empty == "", repr(empty))

    # 用过的记忆要打标记：再生成一次不该还用同一条
    second_line = compose(chat_id="c2c:T", db_path=tenant_db_path, store=store,
                          now=datetime(2026, 11, 3, 10, 0), rng=random.Random(11))
    check("★★ 提过的记忆不会立刻再用一次",
          "做饭" not in second_line, second_line)

    store.log_event("c2c:G", "sent", {"text": noon})
    again = compose(chat_id="c2c:G", db_path=empty_db, store=store,
                    now=datetime(2026, 11, 3, 12, 5), rng=random.Random(4))
    check("★★ 不重复最近说过的话", again != noon, f"{noon} vs {again}")

    # tick 遇到空内容 → 记 drop_empty，不发
    store.set_config("enabled", "true")
    armed2 = P.on_user_message(store, "c2c:H", "在吗", now=datetime(2026, 11, 3, 0, 30),
                               rng=random.Random(9))
    store.update_state("c2c:H", next_due_at="2026-11-03T03:00:00")
    empty_sent: list = []
    actions_h = P.tick(store, now=datetime(2026, 11, 3, 9, 0),
                       sender=lambda c, t: empty_sent.append((c, t)),
                       content=lambda chat_id, state, cfg: "")
    check("★★ 内容为空 → 本次不发",
          all(chat != "c2c:H" for chat, _ in empty_sent), str(empty_sent))
    check("★★ 记了一条 dropped_empty",
          any(item["kind"] == "dropped_empty"
              for item in store.list_events(chat_id="c2c:H")),
          str([item["kind"] for item in store.list_events(chat_id="c2c:H")]))
    check("★★ 排期被清掉，不会反复重试",
          store.get_state("c2c:H")["next_due_at"] == "",
          store.get_state("c2c:H")["next_due_at"])

    # ------------------------------------------------------------ 15
    section("15. ★★ 预览：只生成给你看，不发、不改状态")
    state_before = store.get_state("c2c:E")
    sent_before = len(sent)
    preview_op = runner.submit("proactive.preview", {"chat_id": "c2c:E"}, reason="测试预览")
    check("★★ 预览走执行器成功", preview_op["status"] == "succeeded", str(preview_op)[:120])
    payload = json.loads(preview_op.get("result_json") or "{}")
    check("★★ 返回了文本或明确的空", "text" in payload, str(payload)[:120])
    check("★★ 预览不改状态",
          store.get_state("c2c:E") == state_before, "状态被预览改了")
    check("★★ 预览不发消息", len(sent) == sent_before, str(sent))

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
