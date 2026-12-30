"""会话身份验收：唯一、可持久、重启不碰撞 + 线历史跨 session（审计 2026-10-24 P0-1）。

## 这一批防什么

1. `session_id` 由消息条数推导 → 两次同样长度的会话碰撞；
2. 进程重启后 session_id 变了 → L1/压缩/时间线把同一会话当新会话；
3. 重启后 history 为空 → 压缩页 + 当前消息之间断层；
4. **按线取历史取成"最早那批"** —— 线上超过 limit 之后，进 prompt 的是很久以前，
   而且不报错（回答像失忆，日志一片正常）。2026-10-25 补；
5. **thread_id 只在 meta 里、没有真列** —— 迁移/旁路写入一旦不同步，按线取会悄悄少几条；
6. **老库没有 thread_id 列时迁移不回填** → 整条线的老原文对新代码不可见。

## 跑法

    python verify_session_identity.py
"""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

_passed = 0
_failed = 0
_failures: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    global _passed, _failed
    if condition:
        _passed += 1
        print(f"  [OK]   {name}")
    else:
        _failed += 1
        _failures.append(name)
        print(f"  [FAIL] {name}  {detail}")


def section(title: str) -> None:
    print(f"\n=== {title} ===")


_INJECTIONS = {
    "reset_uses_turns": lambda: _inject_reset_uses_turns(),
    "thread_query_oldest_first": lambda: _inject_thread_query_oldest_first(),
    "migration_no_backfill": lambda: _inject_migration_no_backfill(),
}


def _inject_thread_query_oldest_first() -> None:
    """退回旧实现：按时间**升序**取 limit 条 —— 拿到的是"最早那批"。

    这就是 4d/4e 要抓的那个缺陷：不抛异常、不报错，只是回答用错了原文。
    """
    from store.log_store import LogStore

    def patched(self, thread_id, limit=1000, *, before=None, types=None):
        if not thread_id:
            return []
        with self._cursor() as conn:
            rows = conn.execute(
                "SELECT * FROM memories WHERE thread_id = ?"
                " ORDER BY timestamp ASC LIMIT ?",
                (str(thread_id), int(limit)),
            ).fetchall()
        return [self._to_dict(r) for r in rows]

    LogStore.query_by_thread = patched


def _inject_migration_no_backfill() -> None:
    """退回"只加列、不回填"的迁移：老库的线历史**看不见**，且不报错。

    注意要同时改**迁移清单里的函数对象** —— `_MIGRATIONS` 在 import 时
    就把函数记下来了，只改类属性不会生效（那会让这条注入看起来"没抓住"）。
    """
    from store import log_store as ls

    def patched(conn: sqlite3.Connection) -> None:
        existing = {row["name"] for row in conn.execute("PRAGMA table_info(memories)")}
        if "thread_id" not in existing:
            conn.execute("ALTER TABLE memories ADD COLUMN thread_id TEXT")

    ls.LogStore._m003_thread_column = staticmethod(patched)
    ls._MIGRATIONS = [
        (version, name, patched if version == 3 else fn)
        for version, name, fn in ls._MIGRATIONS
    ]


def _inject_reset_uses_turns() -> None:
    """退回旧逻辑：session_id = im-{chat}-r{turns}。"""
    from im_adapter import SessionRegistry, SessionState

    def patched(self, chat_id):
        old = self._sessions.get(chat_id)
        turns = old.turns if old else 0
        self._sessions[chat_id] = SessionState(
            session_id=f"{self.prefix}-{chat_id}-r{turns}"
        )

    SessionRegistry.reset = patched


def main() -> int:
    from im_adapter import SessionRegistry
    from embedding import MockEmbedder
    from memory.memory_stream import MemoryStream
    from memory.scml_mind import build_mind
    from store.log_store import LogStore

    tmp = Path(tempfile.mkdtemp(prefix="scml_sid_"))

    section("1. 同一 chat 稳定，reset 后唯一")
    path = tmp / "sessions.json"
    reg = SessionRegistry(state_path=path)
    first = reg.get("c1").session_id
    check("★ 同一 chat 两次 get 是同一个 session",
          reg.get("c1").session_id == first, first)
    reg.reset("c1")
    second = reg.get("c1").session_id
    check("★★ reset 后 session 变了", second != first, f"{first} -> {second}")
    reg.reset("c1")
    third = reg.get("c1").session_id
    check("★★ 连续两次 reset 不重复", third != second, f"{second} -> {third}")
    check("★ 新 session 不是由 turns 推导",
          not third.endswith("-r0") and "-r" not in third, third)

    section("2. 重启后 session_id 从磁盘恢复")
    reg2 = SessionRegistry(state_path=path)
    check("★★ 新 registry 读到同一个 session", reg2.get("c1").session_id == third,
          f"{reg2.get('c1').session_id} != {third}")

    section("3. 两个相同长度的会话不碰撞")
    other = SessionRegistry(state_path=tmp / "other.json")
    a = other.get("c1").session_id
    other.reset("c1")
    b = other.get("c1").session_id
    check("★★ 相同长度/连续 reset 也不碰撞", a != b, f"{a} / {b}")

    section("4. 重启后从 L0 重建最近原文")
    db = tmp / "mind.db"
    log = LogStore(db)
    embedder = MockEmbedder()
    stream = MemoryStream(log_store=log, embedder=embedder)
    sid = "s-restart"
    for text, kind in (("第一句", "user_msg"), ("第一答", "assistant_msg"),
                       ("第二句", "user_msg"), ("第二答", "assistant_msg")):
        stream.write(text, kind, session_id=sid, domain="study")
    mind = build_mind(str(db), llm_client=object(), embedder=embedder)
    hist = mind.recent_history(sid, limit=3)
    check("★★ 从 L0 重建历史", [h["content"] for h in hist] == ["第一答", "第二句", "第二答"],
          str(hist))

    section("4b. 按逻辑线取历史（主线），不是全塞最近 N 条")
    line_sid = "s-lines"
    stream.write("线一的用户话", "user_msg", session_id=line_sid,
                 extra={"thread_id": "t-line-1"})
    stream.write("线一的助手话", "assistant_msg", session_id=line_sid,
                 extra={"thread_id": "t-line-1"})
    stream.write("线二的用户话", "user_msg", session_id=line_sid,
                 extra={"thread_id": "t-line-2"})
    stream.write("线二的助手话", "assistant_msg", session_id=line_sid,
                 extra={"thread_id": "t-line-2"})
    line_hist = mind.recent_history(line_sid, limit=10, thread_id="t-line-1")
    check("★★ 只取当前线（线一）的历史",
          [h["content"] for h in line_hist] == ["线一的用户话", "线一的助手话"],
          str(line_hist))
    check("★★ 不把线二的原文混进来",
          all("线二" not in h["content"] for h in line_hist), str(line_hist))

    section("4c. Thread 跨 Session：换 epoch 后仍能取到同一条线")
    stream.write("旧 epoch 的线一", "user_msg", session_id="s-old-epoch",
                 extra={"thread_id": "t-cross"})
    stream.write("新 epoch 的线一", "user_msg", session_id="s-new-epoch",
                 extra={"thread_id": "t-cross"})
    cross = mind.recent_history("s-new-epoch", limit=10, thread_id="t-cross")
    check("★★ 新 epoch 能取到旧 epoch 的同一条线",
          [h["content"] for h in cross] == ["旧 epoch 的线一", "新 epoch 的线一"],
          str(cross))

    # ------------------------------------------------ 4d~4g：2026-10-25 补
    #
    # 这一组补的是"线历史**取哪一批**"的语义缺陷：旧实现按时间**升序**取 limit 条，
    # 调用方再切尾巴。线上超过 limit 之后，进 prompt 的是"最早那批"，而不是"最近"，
    # 而且**没有任何报错** —— 回答会像失忆，但日志一片正常。
    section("4d. 按线取的是**最近** N 条，不是最早 N 条")
    long_sid = "s-long"
    for i in range(40):
        stream.write(
            f"长线第{i:02d}句", "user_msg", session_id=long_sid,
            timestamp=f"2026-10-25T10:00:{i:02d}+08:00",
            extra={"thread_id": "t-long"},
        )
    tail = log.query_by_thread("t-long", 5)
    check("★★ 取到的是最后 5 条（升序排列）",
          [r["content"] for r in tail]
          == [f"长线第{i:02d}句" for i in range(35, 40)],
          str([r["content"] for r in tail]))
    long_hist = mind.recent_history(long_sid, limit=6, thread_id="t-long")
    check("★★ 走 recent_history 也是最近 6 条",
          [h["content"] for h in long_hist]
          == [f"长线第{i:02d}句" for i in range(34, 40)],
          str([h["content"] for h in long_hist]))

    section("4e. before 往前翻页（边界含，不静默丢条）")
    page = log.query_by_thread("t-long", 3, before="2026-10-25T10:00:09+08:00")
    check("★★ before 之后的都不返回，且按升序",
          [r["content"] for r in page]
          == ["长线第07句", "长线第08句", "长线第09句"],
          str([r["content"] for r in page]))
    first_page = log.query_by_thread("t-long", 2)
    check("★ 第一页就是最后两条",
          [r["content"] for r in first_page]
          == ["长线第38句", "长线第39句"],
          str([r["content"] for r in first_page]))

    section("4f. 只取对话（reflection 之类不占名额）")
    stream.write("长线的反思", "reflection", session_id=long_sid,
                 timestamp="2026-10-25T10:00:41+08:00",
                 extra={"thread_id": "t-long"})
    convo = log.query_by_thread(
        "t-long", 2, types=("user_msg", "assistant_msg"))
    check("★ types 过滤后拿到的还是对话，不被 reflection 挤掉",
          [r["content"] for r in convo] == ["长线第38句", "长线第39句"],
          str([r["content"] for r in convo]))
    mixed = log.query_by_thread("t-long", 1)
    check("★ 不过滤时最近一条就是那条 reflection（证明它真的写进去了）",
          [r["content"] for r in mixed] == ["长线的反思"],
          str([r["content"] for r in mixed]))

    section("4g. 写入时 thread_id 进真列（老写法 meta 也不会漏）")
    plain_id = stream.write("只走 meta 的一条", "user_msg",
                            session_id=long_sid,
                            timestamp="2026-10-25T11:00:00+08:00",
                            extra={"thread_id": "t-dual"})
    top_id = log.add({
        "id": "row-top-thread", "session_id": long_sid,
        "content": "顶层字段那条", "type": "user_msg",
        "timestamp": "2026-10-25T11:01:00+08:00",
        "thread_id": "t-dual",
    })
    got_plain = log.get(plain_id)
    got_top = log.get(top_id)
    check("★★ extra={'thread_id'} 会同时写进真列",
          str(got_plain.get("thread_id") or "") == "t-dual",
          str(got_plain.get("thread_id")))
    check("★★ 顶层 thread_id 也会补进 meta（一处真值，两边一致）",
          (got_top.get("meta") or {}).get("thread_id") == "t-dual",
          str(got_top.get("meta")))
    check("★★ 两条都在同一条线上",
          [r["content"] for r in log.query_by_thread("t-dual", 10)]
          == ["只走 meta 的一条", "顶层字段那条"],
          str([r["content"] for r in log.query_by_thread("t-dual", 10)]))

    # 两处给了不一样的线：必须**报错**，不许二选一糊过去。
    # （"选一个"看起来更宽容，但会让另一处悄悄变成假话，而假话正是"按线取不到"的来源。）
    conflicted = False
    try:
        log.add({
            "id": "row-conflict", "session_id": long_sid,
            "content": "两处不一致", "type": "user_msg",
            "timestamp": "2026-10-25T11:02:00+08:00",
            "thread_id": "t-a", "meta": {"thread_id": "t-b"},
        })
    except ValueError:
        conflicted = True
    check("★★ 两处 thread_id 不一致时直接报错（不静默选一个）", conflicted)

    section("4h. 老库（没有 thread_id 列）迁移后能按线取，且不猜线")
    old_db = tmp / "old_shape.db"
    conn = sqlite3.connect(str(old_db))
    conn.executescript(
        """
        CREATE TABLE memories (
            id TEXT PRIMARY KEY, session_id TEXT, content TEXT NOT NULL,
            importance REAL DEFAULT 0.5, timestamp TEXT NOT NULL,
            type TEXT NOT NULL, domain TEXT, source_ref TEXT, embedding BLOB,
            intent_trust TEXT DEFAULT 'high', consolidated INTEGER DEFAULT 0,
            archived INTEGER DEFAULT 0, meta TEXT
        );
        """
    )
    old_rows = [
        ("old-1", "老库的线一", "2026-10-24T10:00:00+08:00", {"thread_id": "t-old"}),
        ("old-2", "老库的线二", "2026-10-24T10:01:00+08:00", {"thread_id": "t-old"}),
        ("old-3", "老库没线的一条", "2026-10-24T10:02:00+08:00", {}),
    ]
    for rid, content, ts, meta in old_rows:
        conn.execute(
            "INSERT INTO memories (id, session_id, content, timestamp, type, meta)"
            " VALUES (?,?,?,?,?,?)",
            (rid, "s-old-db", content, ts, "user_msg",
             json.dumps(meta, ensure_ascii=False)),
        )
    conn.commit()
    conn.close()
    old_log = LogStore(old_db)
    backfilled = old_log.query_by_thread("t-old", 10)
    check("★★ 老库回填后按线取得到（不用手工改库）",
          [r["content"] for r in backfilled] == ["老库的线一", "老库的线二"],
          str([r["content"] for r in backfilled]))
    keep_none = old_log.get("old-3")
    check("★★ 没线的行保持 NULL（不猜线）",
          keep_none.get("thread_id") is None, str(keep_none.get("thread_id")))

    section("4i. ★★ 接缝：宿主跑一轮，线的标记真的落到 L0；/new 之后还能取回来")
    #
    # 前面测的都是存储层。这一段测的是**接缝**（本项目前三次被抓到的缺陷全是接缝）：
    # 宿主到底有没有把 thread_id 一路传到 L0，以及换了 epoch 之后还能不能按线取回。
    from im_adapter import MindAdapter
    from llm import MockClient
    from memory.message_model import MessageStore

    class _SeamPlatform:
        name = "fake"
        supports_cq_code = False
        split_bubbles = False
        supports_side_chat = False
        supports_emote_message = False

    class _SeamIncoming:
        is_card_action = False
        attachments: list = []

        def __init__(self, chat_id: str, text: str) -> None:
            self.chat_id = chat_id
            self.text = text
            self.message_id = f"seam-{abs(hash(text))}"

    seam_db = tmp / "seam.db"
    seam_mind = build_mind(str(seam_db), llm_client=MockClient(),
                           embedder=embedder)
    seam_store = MessageStore(tmp / "seam_msgs.db")
    seam_adapter = MindAdapter(
        seam_mind, _SeamPlatform(), log=lambda *_: None,
        message_store=seam_store,
    )
    seam_adapter.handle_message(_SeamIncoming("c-seam", "「某公司」那个申请计划我提交了"))
    seam_line = seam_store.active_thread("c-seam")
    seam_rows = seam_mind.log_store.query_by_thread(seam_line or "", 50)
    check("★★ 一问一答都带线落进 L0",
          [r["type"] for r in seam_rows] == ["user_msg", "assistant_msg"]
          and all(str(r.get("thread_id") or "") == str(seam_line) for r in seam_rows),
          str([(r["type"], r.get("thread_id")) for r in seam_rows]))

    seam_adapter.handle_message(_SeamIncoming("c-seam", "/new"))
    seam_new_sid = seam_adapter.sessions.get("c-seam").session_id
    seam_back = seam_mind.recent_history(seam_new_sid, limit=10,
                                        thread_id=seam_line)
    check("★★ /new 换了 epoch 之后，仍能按线取回上一段的原文",
          len(seam_back) == 2
          and seam_back[0]["role"] == "user"
          and seam_back[0]["content"].startswith("「某公司」那个申请计划")
          and seam_back[1]["role"] == "assistant",
          str([(h["role"], h["content"][:10]) for h in seam_back]))

    section("5. prompt 不再只带 6 条（会话内记忆窗口）")
    import config
    from agent.graph import Nodes

    class FakeResponse:
        content = "好"
        backend = "fake"
        prompt_tokens = 1
        completion_tokens = 1
        total_tokens = 2
        cache_hit_tokens = 0
        cache_miss_tokens = 0
        cache_hit_rate = 0.0
        truncated_by_reasoning = False

    class FakeLLM:
        def __init__(self):
            self.calls = []

        def chat(self, messages, **kwargs):
            self.calls.append(messages)
            return FakeResponse()

    llm = FakeLLM()
    nodes = Nodes(memory_stream=None, retriever=None, llm_client=llm)
    history = [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"历史第{i}句"}
        for i in range(10)
    ]
    nodes.respond({
        "session_id": "s-window",
        "user_text": "刚才说过什么",
        "messages": history,
        "retrieved": [],
        "metrics": {},
    })
    joined = "\n".join(m["content"] for m in llm.calls[0])
    check("★★ 10 条历史全部进了 prompt", all(f"历史第{i}句" in joined for i in range(10)),
          f"config={config.HISTORY_PROMPT_MESSAGES}")
    check("★ 默认窗口 >= 12",
          config.HISTORY_PROMPT_MESSAGES >= 12, str(config.HISTORY_PROMPT_MESSAGES))

    print(f"\n{'=' * 46}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("失败明细：")
        for name in _failures:
            print(f"  - {name}")
    print(f"SCML-VERIFY passed={_passed} failed={_failed}")
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    import os

    injection = os.environ.get("SCML_INJECT")
    if injection:
        _INJECTIONS[injection]()
    sys.exit(main())
