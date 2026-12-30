"""工作集 CLOCK（二次机会 + 堆 + 候补区）验收（2026-10-26）。

## 这一批防什么

用户 2026-10-26 的设计：

> 借用页面置换算法 clock 的思想 …… 被换进工作集也要降一级吧，
> 不然都是满的，你后面怎么知道换哪个

以及 2026-10-18 的"冗余"：

> 数量可以临时多 1 到 2 个的冗余，用于额外加入主题，相当于是会话的堆了

最容易悄悄坏掉、而且**都不报错**的几件事：

1. **扫描只跳过不降温** → 全满时指针一直转，收不掉任何一条（死循环的雏形）；
2. **换入新线不降温** → 全员满格，"第二次机会"永远用不掉，等于退化成 FIFO；
3. **刚提过的线被收掉** → 这正是 CLOCK 要防的那件事（LRU 的老毛病）；
4. **候补区不遣送** → 候补无限增长，等于第二个主集；
5. **堆不设上限** → 一堆模糊话题把主集挤空；
6. **堆/候补也进 prompt** → 总容量 8+2+3 撑爆上下文。

## 跑法

    python verify_thread_clock.py
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

_passed = 0
_failed = 0
_failures: list[str] = []

RESULT_MARKER = "SCML-VERIFY"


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


_INJECTIONS = {
    "no_second_chance": lambda: _inject_no_second_chance(),
    "no_decay_on_swap_in": lambda: _inject_no_decay(),
    "victim_never_retires": lambda: _inject_victim_never_retires(),
    "heap_never_confirms": lambda: _inject_heap_never_confirms(),
}


def _inject_no_second_chance() -> None:
    """扫描时**不再给第二次机会**：不看温度，直接收第一条（退化成 FIFO）。

    后果：刚提过的线会被收掉 —— CLOCK 的全部价值就在这里。
    """
    from memory import thread_clock as tc

    def patched(store, chat_id, main):
        ordered = sorted(main, key=lambda t: int(t.get("seq") or 0))
        pos = int(store.clock_pos(chat_id))
        ring = [t for t in ordered if int(t.get("seq") or 0) > pos]
        ring += [t for t in ordered if int(t.get("seq") or 0) <= pos]
        if not ring:
            return None
        victim = str(ring[0]["thread_id"])
        store.set_clock_pos(chat_id, int(ring[0].get("seq") or 0))
        return victim

    tc._scan_one = patched


def _inject_no_decay() -> None:
    """换入新线时**不降温**：全员满格，第二次机会永远用不掉。"""
    from memory import thread_clock as tc

    original = tc.on_new_thread

    def patched(store, chat_id, thread_id):
        return original(store, chat_id, thread_id) if False else tc.make_room(store, chat_id)

    tc.on_new_thread = patched


def _inject_heap_never_confirms() -> None:
    """候选线永不确认 → 连说两句就变成两条垃圾线。"""
    from memory import message_model as mm

    mm._recent_heap_line = lambda store, chat_id: None


def _inject_victim_never_retires() -> None:
    """候补区**永不遣送**：容量调成极大，候补就会长成第二个主集。"""
    import config

    config.THREAD_VICTIM_SIZE = 10 ** 6


def main() -> int:
    import config
    from memory import thread_clock as tc
    from memory.message_model import (
        OUTCOME_NEW, OUTCOME_NO_ROOM, track_message,
    )
    from store.message_store import MessageStore

    tmp = Path(tempfile.mkdtemp(prefix="scml_clock_"))

    # ------------------------------------------------------------ 1
    section("1. 温度：换入一条新线，老线全体 −1（用户 2026-10-26 的要求）")
    store = MessageStore(tmp / "t1.db")
    ids = []
    for i in range(3):
        tid = store.create_thread("c1", title=f"话题{i}", title_source="entity",
                                  entities=[f"e{i}"])
        store.ingest(chat_id="c1", text=f"第{i}句", thread_id=tid)
        tc.on_new_thread(store, "c1", tid)
        ids.append(tid)
    bits = [int(store.get_thread(tid)["ref_bits"]) for tid in ids]
    check("★★ 最新一条满格 3，往前依次 2、1（每换入一条全体 −1）",
          bits == [1, 2, 3], str(bits))
    check("★ 挪一下就是「被换进工作集也要降一级」的实际效果",
          bits[0] < bits[1] < bits[2], str(bits))

    # ------------------------------------------------------------ 2
    section("2. 容量：主集超过 %d 条 → 用 CLOCK 收进候补区" % config.THREAD_WORKING_SET)
    for i in range(3, 9):
        tid = store.create_thread("c1", title=f"话题{i}", title_source="entity",
                                  entities=[f"e{i}"])
        store.ingest(chat_id="c1", text=f"第{i}句", thread_id=tid)
        tc.on_new_thread(store, "c1", tid)
    main_zone = store.threads_in_zone("c1", "main")
    victim_zone = store.threads_in_zone("c1", "victim")
    dormant = [t for t in store.list_threads("c1") if t["status"] == "dormant"]
    check("★★ 主集恰好 %d 条" % config.THREAD_WORKING_SET,
          len(main_zone) == int(config.THREAD_WORKING_SET), str(len(main_zone)))
    check("★★ 被挤出的进了候补区（不是直接判死）", len(victim_zone) >= 1,
          str(len(victim_zone)))
    check("★ 候补区还没满时，没有线被真正遣送", len(dormant) == 0, str(len(dormant)))

    # ------------------------------------------------------------ 3
    section("3. ★★ 第二次机会：指针下那条刚提过的，不会被收")
    #
    # 这一条必须把"指针位置"摆在 `hot` 上：如果只把一条随便的线弄热，
    # FIFO 也会绕过它（因为它在环的后半段），断言就抓不到"没有第二次机会"。
    pos = int(store.clock_pos("c1"))
    ordered = sorted(store.threads_in_zone("c1", "main"),
                     key=lambda t: int(t.get("seq") or 0))
    ring = [t for t in ordered if int(t.get("seq") or 0) > pos]
    ring += [t for t in ordered if int(t.get("seq") or 0) <= pos]
    hot = str(ring[0]["thread_id"])
    for t in ordered:                      # 先全体归零，只留它热
        store.set_thread_lifecycle(str(t["thread_id"]), ref_bits=0)
    tc.touch(store, hot)                   # 指针下这条满格
    before_victim = {t["thread_id"] for t in store.threads_in_zone("c1", "victim")}
    extra = store.create_thread("c1", title="新话题", title_source="entity",
                                entities=["新"])
    store.ingest(chat_id="c1", text="新的一句", thread_id=extra)
    tc.on_new_thread(store, "c1", extra)
    after_victim = {t["thread_id"] for t in store.threads_in_zone("c1", "victim")}
    moved = after_victim - before_victim
    check("★★ 被收走的是「冷的」，不是指针下那条刚提过的",
          hot not in moved, f"hot={hot[:8]} moved={[m[:8] for m in moved]}")
    check("★★ 刚提过的那条仍在主集里",
          any(t["thread_id"] == hot and t["zone"] == "main"
              for t in store.threads_in_zone("c1", "main")))

    # ------------------------------------------------------------ 4
    section("4. 复活：候补区被提到 → 回主集（温度满格）")
    victim = store.threads_in_zone("c1", "victim")[0]
    report = tc.touch(store, victim["thread_id"])
    revived = store.get_thread(victim["thread_id"])
    check("★★ 从候补区复活（report 标明来源）",
          report.get("promoted") is True and report.get("from") == "victim",
          str(report))
    check("★★ 复活后：在主集、温度满格",
          revived["zone"] == "main" and int(revived["ref_bits"]) == 3,
          f"zone={revived['zone']} bits={revived['ref_bits']}")
    check("★ 主集仍然不超过容量（复活会顺手腾一次位置）",
          len(store.threads_in_zone("c1", "main")) <= int(config.THREAD_WORKING_SET),
          str(len(store.threads_in_zone("c1", "main"))))

    # ------------------------------------------------------------ 5
    section("5. 候补区满了 → 真正遣送（status=dormant，不再进 prompt）")
    #
    # 用**配置里的容量**算总条数（不临时改配置）：这样"候补区永不遣送"这条注入
    # 才抓得到 —— 它把 VICTIM_SIZE 调成极大，本段就一条也遣送不掉。
    store5 = MessageStore(tmp / "t5.db")
    # ⚠️ 必须**封顶**：`victim_never_retires` 那条注入会把 VICTIM_SIZE 调成 1e6，
    #    不封顶的话这里要建一百万条线（实测直接把门禁挂住）。
    #    封顶之后它照样抓得到 —— 因为那种情况下"一条都没遣送"。
    total = min(
        int(config.THREAD_WORKING_SET) + int(config.THREAD_VICTIM_SIZE) + 2,
        40,
    )
    for i in range(total):
        tid = store5.create_thread("c5", title=f"话题{i}", title_source="entity",
                                   entities=[f"x{i}"])
        store5.ingest(chat_id="c5", text=f"第{i}句", thread_id=tid)
        tc.on_new_thread(store5, "c5", tid)
    sent_away = [t for t in store5.list_threads("c5") if t["status"] == "dormant"]
    check("★★ 候补区满了之后有线被真正遣送", len(sent_away) >= 1, str(len(sent_away)))
    check("★ 遣送的不再占主集名额",
          len(store5.threads_in_zone("c5", "main")) <= int(config.THREAD_WORKING_SET),
          str(len(store5.threads_in_zone("c5", "main"))))

    # ------------------------------------------------------------ 6
    section("6. 堆：证据不足的新话题（用户 2026-10-18 的「冗余」）")
    store6 = MessageStore(tmp / "t6.db")
    check("★★ 有实体 → 主集", tc.choose_zone(
        store6, "c6", title_source="entity", signal="default") == "main")
    check("★★ 明确换话题（转折词）→ 主集", tc.choose_zone(
        store6, "c6", title_source="truncated", signal="transition") == "main")
    check("★★ 两样都没有 → 堆（拿不准，先用冗余观察）", tc.choose_zone(
        store6, "c6", title_source="truncated", signal="default") == "heap")

    for i in range(int(config.THREAD_HEAP_SIZE)):
        tid = store6.create_thread("c6", title=f"模糊{i}", title_source="truncated",
                                   zone="heap")
        store6.ingest(chat_id="c6", text=f"模糊第{i}句", thread_id=tid)
    check("★★ 堆满了就不再收（返回 None = 不建线）", tc.choose_zone(
        store6, "c6", title_source="truncated", signal="default") is None)

    # 走过主路径：堆满时不建线、消息仍然落库
    store7 = MessageStore(tmp / "t7.db")
    for i in range(int(config.THREAD_HEAP_SIZE)):
        store7.create_thread("c7", title=f"模糊{i}", title_source="truncated",
                             zone="heap")
    before_raw = int(store7.counts().get("raw_message", 0))
    result = track_message(store7, "c7", "今天在公司楼下看到一只特别瘦的流浪猫")
    after_raw = int(store7.counts().get("raw_message", 0))
    check("★★ 堆满时：不建线（outcome=no_room）",
          result.get("outcome") == OUTCOME_NO_ROOM, str(result))
    check("★★ 但消息照样落库（不静默丢）", after_raw == before_raw + 1,
          f"{before_raw} -> {after_raw}")

    # 对照：主集没满时，模糊话题会建线（只是进堆）
    store8 = MessageStore(tmp / "t8.db")
    ok_result = track_message(store8, "c8", "今天在公司楼下看到一只特别瘦的流浪猫")
    check("★ 第一句模糊话题仍然建线（进堆，别一上来就不建）",
          ok_result.get("outcome") == OUTCOME_NEW, str(ok_result))

    # ------------------------------------------------------------ 7
    section("7. 堆和候补区都不进 prompt（总容量 10+ 也不撑上下文）")
    from memory.working_set import build_working_set

    store9 = MessageStore(tmp / "t9.db")
    main_tid = store9.create_thread("c9", title="主集话题", title_source="entity",
                                    entities=["主"])
    store9.ingest(chat_id="c9", text="主集最新一条", thread_id=main_tid)
    store9.set_active_thread("c9", main_tid)
    heap_tid = store9.create_thread("c9", title="堆话题", title_source="truncated",
                                    zone="heap")
    store9.ingest(chat_id="c9", text="堆里的一条", thread_id=heap_tid)
    victim_tid = store9.create_thread("c9", title="候补话题", title_source="truncated",
                                      zone="victim")
    store9.ingest(chat_id="c9", text="候补里的一条", thread_id=victim_tid)
    hits = build_working_set(store9, "c9")
    contents = [h.content for h in hits]
    check("★★ 只有主集那一条进了展开", contents == ["主集最新一条"], str(contents)

          )
    check("★ 堆/候补被排除（不是被截断，是根本没进候选）",
          all("堆里" not in c and "候补里" not in c for c in contents), str(contents))

    # ------------------------------------------------------------ 7b
    #
    # 2026-10-26 延迟确认：一条"没头没尾"的消息先落候选（heap），
    # 第二条**仍然没头没尾**才确认是同一条并转正。
    # 这样既不把模糊消息硬塞进旧线，也不会连说两句就变成两条线。
    section("7b. ★★ 延迟确认：第一条落候选，第二条才转正")
    store_c = MessageStore(tmp / "confirm.db")
    first = track_message(store_c, "cc", "今天食堂的菜有点咸")
    check("★ 第一条模糊消息 → 建候选线（heap）",
          first.get("outcome") == OUTCOME_NEW
          and store_c.get_thread(first["thread_id"])["zone"] == "heap",
          str(first))
    second = track_message(store_c, "cc", "食堂今天人还特别多")
    check("★★ 第二条仍然没头没尾 → 并进候选并**转正**",
          second.get("outcome") == "reuse"
          and second.get("signal") == "heap_confirm"
          and store_c.get_thread(second["thread_id"])["zone"] == "main",
          str(second))
    check("★★ 两条消息在同一条线上（没有变成两条垃圾线）",
          len(store_c.list_threads("cc")) == 1
          and len(store_c.messages_of_thread(second["thread_id"])) == 2,
          str(len(store_c.list_threads("cc"))))

    # 反例：第二条有转折词（明确换话题）→ 不该被并进候选
    store_d = MessageStore(tmp / "confirm2.db")
    track_message(store_d, "cd", "今天食堂的菜有点咸")
    other = track_message(store_d, "cd", "对了，我把项目文档提交了")
    check("★★ 第二条明确换话题（转折词）→ 不并进候选",
          other.get("outcome") == OUTCOME_NEW, str(other))
    check("★ 于是确实是两条线（候选 + 新主集线）",
          len(store_d.list_threads("cd")) == 2,
          str(len(store_d.list_threads("cd"))))


    # ------------------------------------------------------------ 8
    section("8. 总开关：关掉就退回「按最近使用截断」（可回滚、可对比）")
    saved_on = bool(config.THREAD_CLOCK_ENABLED)
    try:
        config.THREAD_CLOCK_ENABLED = False
        store10 = MessageStore(tmp / "t10.db")
        for i in range(int(config.THREAD_WORKING_SET) + 2):
            tid = store10.create_thread("c10", title=f"话题{i}",
                                        title_source="entity", entities=[f"y{i}"])
            store10.ingest(chat_id="c10", text=f"第{i}句", thread_id=tid)
            tc.on_new_thread(store10, "c10", tid)
        # ⚠️ 这条断言必须在 try 里面：`finally` 会把开关恢复，跑到外面就成了测"开"
        zone_off = tc.choose_zone(store10, "c10", title_source="truncated",
                                  signal="default")
    finally:
        config.THREAD_CLOCK_ENABLED = saved_on
    check("★★ 关掉后不收回（主集会超过容量，行为与以前一致）",
          len(store10.threads_in_zone("c10", "main")) > int(config.THREAD_WORKING_SET),
          str(len(store10.threads_in_zone("c10", "main"))))
    check("★ 关掉后新线一律进主集", zone_off == "main", str(zone_off))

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
