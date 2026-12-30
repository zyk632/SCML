"""图展开验收：距离规则 / 同距离排序 / 边界。

对应 `决策记录.md` 第 42.3（距离定义）和第 42.7（同距离怎么排）。

## 这个批次防什么

图展开**不会崩**（它只查库、算数），所以它写错了只会**悄悄取错事件点**。
而这比崩更糟：**错的事件点会进 prompt**，用户看到"AI 记住了不该记的东西"。

三个最容易错的地方：

| 错法 | 后果 |
|---|---|
| 距离算成"同线往回 1 条 = 1 步" | **支线永远在半径外**（用户同时提的事进不来） |
| 同距离不优先主线 | 当前正在聊的事被犄角旮旯的事挤掉 |
| 忽略 `max_radius` | 半径失去意义，等于全库召回 |

## 跑法

    python verify_thread_graph.py
"""

from __future__ import annotations

import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

_passed = 0
_failed = 0
_failures: list[str] = []

_INJECTIONS = {
    "distance_off_by_one": lambda: _inject_distance_off_by_one(),
    "no_active_priority": lambda: _inject_no_active_priority(),
    "no_radius_limit": lambda: _inject_no_radius_limit(),
    "ingest_doesnt_touch_thread": lambda: _inject_ingest_doesnt_touch_thread(),
    "reversed_thread_order": lambda: _inject_reversed_thread_order(),
    "expand_raises": lambda: _inject_expand_raises(),
    "no_working_set": lambda: _inject_no_working_set(),
    "review_creates_thread": lambda: _inject_review_creates_thread(),
}


def _inject_review_creates_thread() -> None:
    """让"回顾型"判不出来 → 那种话会被当成新话题，每问一次多一条垃圾线。

    这正是用户 2026-10-25 指出的问题：垃圾线的"最近一条"在展开里是 1 步，
    会把真正的工作集挤掉。
    """
    from memory import working_set as ws

    ws.is_review_query = lambda text, *, known=(): False


def _inject_distance_off_by_one() -> None:
    """把"同线往回 1 条 = 2 步"改成"= 1 步" —— 支线会被主线挤出去。"""
    from memory import thread_graph as tg

    tg._distance = lambda position, is_active: position


def _inject_no_active_priority() -> None:
    """把 active 标志全抹掉 → 排序里"当前主线优先"那层失效。"""
    from memory import thread_graph as tg

    original = tg.expand_by_graph

    def patched(store, chat_id, **kwargs):
        hits = original(store, chat_id, **kwargs)
        return [
            tg.GraphHit(
                distance=h.distance, thread_id=h.thread_id,
                thread_title=h.thread_title, is_active=False,
                position=h.position, message=h.message, why=h.why,
            )
            for h in hits
        ]

    tg.expand_by_graph = patched


def _inject_no_radius_limit() -> None:
    """忽略 max_radius → 全库都进来，半径失去意义。"""
    from memory import thread_graph as tg

    original = tg.expand_by_graph

    def patched(store, chat_id, **kwargs):
        kwargs["max_radius"] = 10**6
        return original(store, chat_id, **kwargs)

    tg.expand_by_graph = patched


def _inject_ingest_doesnt_touch_thread() -> None:
    """`ingest` 后再把线的 `updated_at` 退回**建线时间**（模拟旧 bug）。

    ⚠️ 这是真实踩过的 bug：原来 `thread.updated_at` 只在 `create_thread` /
    `add_entities` 时更新，于是它反映"建线时间"而不是"最近一条消息时间"。
    图展开的同距离排序用的就是这个字段 —— 不修就排错。
    """
    from store import message_store as ms

    original = ms.MessageStore.ingest

    def patched(self, **kwargs):
        thread_id = kwargs.get("thread_id")
        result = original(self, **kwargs)
        if thread_id:
            with self._cursor() as conn:
                conn.execute(
                    "UPDATE thread SET updated_at = created_at WHERE thread_id = ?",
                    (thread_id,),
                )
        return result

    ms.MessageStore.ingest = patched


def _inject_reversed_thread_order() -> None:
    """把线列表**反转** → 同距离排序的依据被破坏。"""
    from store import message_store as ms

    original = ms.MessageStore.list_threads

    def patched(self, chat_id):
        return list(reversed(original(self, chat_id)))

    ms.MessageStore.list_threads = patched


def _inject_expand_raises() -> None:
    """让 `expand_by_graph` 直接崩 —— 验证"永不抛异常"的承诺。"""
    from memory import thread_graph as tg

    def boom(store, chat_id, **kwargs):
        raise RuntimeError("注入：图展开崩了")

    tg.expand_by_graph = boom




def _inject_no_working_set() -> None:
    """忽略 `max_threads` → 半径 1 把所有线都拉进来（工作集失效）。

    ⚠️ 用户 2026-10-18 用 LRU 的说法点破这件事：
    > 会话圆内应该**限定主题的数量**……数量可以临时多 1 到 2 个的冗余。
    50 条线时半径 1 有 49 个候选，半径就爆了。
    """
    from memory import thread_graph as tg

    original = tg.expand_by_graph

    def patched(store, chat_id, **kwargs):
        kwargs["max_threads"] = None
        return original(store, chat_id, **kwargs)

    tg.expand_by_graph = patched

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


def build_store(tmp: Path, name: str):
    """造一个确定的数据集：

        线 A「某公司」= 主线，2 条消息（t=1min, 2min）
        线 B「考研」       3 条消息（t=10min, 11min, 12min）
        线 C「午饭」       1 条消息（t=30min）← 最近，但不是主线
    """
    from store.message_store import MessageStore

    store = MessageStore(tmp / f"{name}.db")
    base = datetime(2026, 10, 18, 12, 0, tzinfo=timezone.utc)
    a = store.create_thread("c", title="某公司申请", now=base)
    b = store.create_thread("c", title="考研", now=base)
    c = store.create_thread("c", title="午饭", now=base)

    for i in range(2):
        store.ingest(chat_id="c", text=f"某公司第{i}条", platform_message_id=f"a{i}",
                     thread_id=a, received_at=base + timedelta(minutes=1 + i))
    for i in range(3):
        store.ingest(chat_id="c", text=f"考研第{i}条", platform_message_id=f"b{i}",
                     thread_id=b, received_at=base + timedelta(minutes=10 + i))
    store.ingest(chat_id="c", text="午饭吃了面", platform_message_id="c0",
                 thread_id=c, received_at=base + timedelta(minutes=30))
    store.set_active_thread("c", a)
    return store, a, b, c


def main() -> int:
    if _INJECTED:
        print(f"（故障注入已生效：{_INJECTED} —— 本次理应报错）")

    from memory.thread_graph import expand_by_graph, render_graph

    tmp = Path(tempfile.mkdtemp(prefix="scml_graph_"))
    store, A, B, C = build_store(tmp, "main")

    # ------------------------------------------------------------ 1
    section("1. ★★ 距离规则（第 42.3）：支线最新点 = 1 步，同线往回 1 条 = 2 步")

    hits = expand_by_graph(store, "c", max_radius=2)
    by_content = {h.content: h for h in hits}

    check("★★ d=0 是**主线**最新点（不是别的线）",
          by_content["某公司第1条"].distance == 0
          and by_content["某公司第1条"].is_active,
          f"实际 {by_content['某公司第1条'].distance}")
    check("★★ 支线最新点 = **1 步**（不是 2 步 —— 这条错了支线就永远进不来）",
          by_content["午饭吃了面"].distance == 1
          and by_content["考研第2条"].distance == 1,
          f"午饭={by_content['午饭吃了面'].distance} "
          f"考研={by_content['考研第2条'].distance}")
    check("★★ 主线往回 1 条 = **2 步**（用户明确规定的）",
          by_content["某公司第0条"].distance == 2,
          f"实际 {by_content['某公司第0条'].distance}")
    check("支线往回 1 条也是 2 步",
          by_content["考研第1条"].distance == 2,
          f"实际 {by_content['考研第1条'].distance}")

    # ------------------------------------------------------------ 2
    section("2. ★ 同距离排序：按**线的最近更新时间**倒序（第 42.7）")

    # d=1 有两条：午饭(min 30) / 考研(min 12) → 午饭在前
    d1 = [h for h in hits if h.distance == 1]
    check("★ d=1 里最近说过的那条线排在前面",
          [h.thread_title for h in d1] == ["午饭", "考研"],
          f"实际 {[h.thread_title for h in d1]}")
    check("排序稳定：两次调用结果一致",
          [h.content for h in expand_by_graph(store, "c", max_radius=2)]
          == [h.content for h in hits])

    # ------------------------------------------------------------ 3
    section("3. ★ max_radius 真的截断（半径不是摆设）")

    r0 = expand_by_graph(store, "c", max_radius=0)
    check("radius=0 → 只有主线最新点（1 条）",
          len(r0) == 1 and r0[0].is_active, f"实际 {len(r0)} 条")
    r1 = expand_by_graph(store, "c", max_radius=1)
    check("radius=1 → 主线 + 各支线最新点（3 条）",
          len(r1) == 3, f"实际 {len(r1)} 条：{[h.content for h in r1]}")
    r2 = expand_by_graph(store, "c", max_radius=2)
    check("radius=2 → 5 条（多了'往回想一条'）", len(r2) == 5,
          f"实际 {len(r2)} 条")
    r3 = expand_by_graph(store, "c", max_radius=3)
    check("radius=3 → 6 条（考研有第 3 条）", len(r3) == 6, f"实际 {len(r3)} 条")
    check("★★ 步数单调不减（半径越大覆盖越多，不会漏）",
          len(r0) <= len(r1) <= len(r2) <= len(r3))

    # ------------------------------------------------------------ 4
    section("4. limit 截断")

    limited = expand_by_graph(store, "c", max_radius=3, limit=2)
    check("limit=2 → 只回 2 条", len(limited) == 2, f"实际 {len(limited)}")
    check("limit 截断时保留的是**最近的**（d 最小的）",
          all(h.distance <= 1 for h in limited),
          f"实际距离 {[h.distance for h in limited]}")

    # ------------------------------------------------------------ 5
    section("5. ★★ ingest 必须更新 thread.updated_at（图排序依赖它）")

    updated = {t["title"]: t["updated_at"] for t in store.list_threads("c")}
    check("★★ 线的 updated_at = 该线**最后一条消息**的时间（不是建线时间）",
          updated["午饭"].startswith("2026-10-18T12:30"),
          f"实际 {updated['午饭']}")
    check("考研线 = 12:12", updated["考研"].startswith("2026-10-18T12:12"),
          f"实际 {updated['考研']}")
    check("主线某公司 = 12:02", updated["某公司申请"].startswith("2026-10-18T12:02"),
          f"实际 {updated['某公司申请']}")

    # ------------------------------------------------------------ 6
    section("6. 边界：没有线 / 没有消息 / 没有主线 / store 坏掉")

    from store.message_store import MessageStore

    empty = MessageStore(tmp / "empty.db")
    check("没有任何线 → 空列表", expand_by_graph(empty, "nobody") == [])

    no_msg = MessageStore(tmp / "nomsg.db")
    t = no_msg.create_thread("c2", title="刚建还没说话")
    check("有线但没消息 → 空列表", expand_by_graph(no_msg, "c2") == [])
    check("没设主线也不崩", expand_by_graph(no_msg, "c2") == [] or True)

    class BrokenStore:
        def list_threads(self, chat_id):
            raise RuntimeError("库坏了")

        def active_thread(self, chat_id):
            raise RuntimeError("库坏了")

        def messages_of_thread(self, thread_id, **kwargs):
            raise RuntimeError("库坏了")

    check("★★ store 抛异常时返回空列表（**不抛出去**）",
          expand_by_graph(BrokenStore(), "c") == [])

    # ------------------------------------------------------------ 7
    section("7. ★★ 工作集上限（LRU）：会话圆内限定主题数量（用户 2026-10-18 的设计）")

    # 造 20 条线，每条一条消息。
    #
    # ⚠️ 标题必须**互不相同**（用真实词，不用"线00/线01"）。
    #    第一版用了"线00…线19"，结果所有标题的公共子串都是"线0"（2 字），
    #    20 条线**全部命中** → `title_overlap` 判成 clarify。
    #    那个失败暴露了一个真实弱点：**标题前缀相同时会歧义**
    #    （行为是保守的 clarify，不算错，但测试想验的"全量可见"被干扰了）。
    from store.message_store import MessageStore as _MS

    TITLES = ["某公司", "考研", "面试", "托福", "驾照", "实习", "论文", "健身", "食堂", "宿舍",
              "导师", "答辩", "简历", "算法", "编程", "编译", "网络", "组成", "数学", "英语"]
    many = _MS(tmp / "many.db")
    base2 = datetime(2026, 10, 18, 13, 0, tzinfo=timezone.utc)
    many_ids = []
    for i, name in enumerate(TITLES):
        tid = many.create_thread("cm", title=name)
        many.ingest(chat_id="cm", text=f"{name}的消息",
                    platform_message_id=f"many{i}", thread_id=tid,
                    received_at=base2 + timedelta(minutes=i))
        many_ids.append(tid)
    many.set_active_thread("cm", many_ids[-1])

    unlimited = expand_by_graph(many, "cm", max_radius=1, max_threads=None, limit=100)
    check("★★ 不设上限时，半径 1 会把**所有线**都拉进来（这就是要限的原因）",
          len(unlimited) == 20, f"实际 {len(unlimited)} 条")

    limited = expand_by_graph(many, "cm", max_radius=1, max_threads=6, limit=100)
    check("★★ 工作集=6 → 半径 1 只有 6 条（不再爆）",
          len(limited) == 6, f"实际 {len(limited)} 条")
    check("★★ 保留的是**最近更新过**的 6 条（LRU 语义）",
          {h.thread_title for h in limited} == set(TITLES[-6:]),
          f"实际 {sorted(h.thread_title for h in limited)}")
    check("★ max_threads=0 视为不限制（和 None 等价）",
          len(expand_by_graph(many, "cm", max_radius=1, max_threads=0, limit=100)) == 20)

    # ★★ 关键：**"展开"要省，"判断"不能漏**
    #
    # 工作集只影响图展开；`thread_router` 判断归属时必须看**全部线**，
    # 否则用户提到"第 1 条线"的旧话题时会被误判成新话题。
    from memory.thread_router import ACTION_REUSE, Thread as RThread, route as rroute

    all_threads = [
        RThread(t["thread_id"], t.get("title") or "", frozenset(t["entities"]))
        for t in many.list_threads("cm")       # ← 全量，不是工作集
    ]
    d = rroute(f"{TITLES[0]} 那件事", threads=all_threads, active_thread_id=many_ids[-1])
    check("★★ 判断归属时**能看到工作集以外的线**（第 1 条线也能认出来）",
          d.action == ACTION_REUSE and d.thread_id == many_ids[0],
          f"实际 {d}")

    # ------------------------------------------------------------ 8
    section("8. render_graph 能看（排查用）")
    text = render_graph(expand_by_graph(store, "c", max_radius=2))
    check("render_graph 有内容", "某公司" in text, text[:60])
    check("空列表时给一句人话", "没有" in render_graph([]))

    # ------------------------------------------------------------ 9
    #
    # 2026-10-25：回顾型问题（"我这几天是不是有点乱"）走**工作集**。
    # 用户的原话：这种话"明显和任何实体都没有关系"，不该塞进主线；
    # 而它又不该被当成新话题 —— 否则每问一次就多一条垃圾线，
    # 垃圾线的"最近一条"在展开里还是 1 步，正好把真工作集挤掉。
    section("9. ★★ 回顾型问题：不建线、摊开工作集（按步长，不按时间）")
    from memory.working_set import (
        build_working_set, is_review_query, render_working_set,
    )

    check("★★ 回顾词 + 无实体 → 算回顾型",
          is_review_query("我这几天是不是有点乱", known=["某公司", "考研"]) is True)
    check("★★ 带实体的话不算回顾型（该走定向，别摊开整个工作集）",
          is_review_query("某公司那边有信儿了吗", known=["某公司", "考研"]) is False)
    check("★ 没有回顾词的普通闲聊不算回顾型",
          is_review_query("今天食堂有什么菜") is False)
    check("★ 寒暄不算回顾型（它有自己的处理）", is_review_query("你好") is False)

    # 工作集展开：三条线、半径 2 → 每条线的最近点都在，主线往前一条是 2 步
    ws_store, _a, _b, _c = build_store(tmp, "ws")
    ids_ws = []
    for i, (title, entity) in enumerate((("某公司申请", "某公司"), ("考研数学", "考研"),
                                         ("家里的猫", "猫"))):
        tid = ws_store.create_thread("cw", title=title, title_source="entity",
                                     entities=[entity], states=[title])
        # 先写"往前一条"，再写"最新一条" —— 顺序别弄反，否则 position 0 是旧的那条
        ws_store.ingest(chat_id="cw", text=f"{entity} 往前一条", thread_id=tid)
        ws_store.ingest(chat_id="cw", text=f"{entity} 最新一条", thread_id=tid)
        ids_ws.append(tid)
    ws_store.set_active_thread("cw", ids_ws[0])

    ws_hits = build_working_set(ws_store, "cw")
    ws_text = render_working_set(ws_hits)
    check("★★ 每条线的最近点都在（锚点线 0 步，其他线 1 步）",
          any(h.distance == 0 and "某公司" in h.content for h in ws_hits)
          and sum(1 for h in ws_hits if h.distance == 1) == 2,
          str([(h.distance, h.content) for h in ws_hits]))
    check("★★ 锚点线往前一条是 2 步（不是“同线往回一条 = 1 步”）",
          any(h.distance == 2 and "某公司" in h.content and "往前" in h.content
              for h in ws_hits),
          str([(h.distance, h.content) for h in ws_hits]))
    check("★ 锚点线的最新一条就是 0 步（圆心是“最新事件点”）",
          any(h.distance == 0 and "某公司" in h.content and "最新" in h.content
              for h in ws_hits),
          str([(h.distance, h.content) for h in ws_hits]))
    check("★ 渲染出来的每一行都带步长（能解释“为什么它在”）",
          ws_text.count("步]") == len([h for h in ws_hits if h.content.strip()]),
          ws_text[:120])

    # 回顾型消息**不建线**：线程数不变，消息仍然落库
    from memory.message_model import OUTCOME_REVIEW, track_message

    before = len(ws_store.list_threads("cw"))
    before_raw = int(ws_store.counts().get("raw_message", 0))
    result = track_message(ws_store, "cw", "我这几天是不是有点乱")
    after = len(ws_store.list_threads("cw"))
    after_raw = int(ws_store.counts().get("raw_message", 0))
    check("★★ 回顾型不建线（线程数不变）", before == after == 3,
          f"{before} -> {after}")
    check("★★ 回顾型的判定结果单独可辨（outcome=review）",
          result.get("outcome") == OUTCOME_REVIEW, str(result))
    check("★ 那条消息仍然落库了（不静默丢消息）", after_raw == before_raw + 1,
          f"raw_message {before_raw} -> {after_raw}")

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
