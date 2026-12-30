"""消息与轮次模型验收：逐条验证外部评审给的六条反例。

## 为什么这个脚本存在

用户 2026-10-16 提的问题：

> 用户不可能说像我们现在这样一次性全给你说完，大概率是**一句一句分开发的**。
> AI 也不可能一次性回复大量文字，也应当**一句一句的发**。

外部评审（`docs/审查/审查与建议_2026-10-16/02`）给的**验收反例**（原话）：

    1. 三条连续输入只触发一次模型回答；
    2. 原始三条都可回溯；
    3. 同一 platform message 重放不触发第二轮；
    4. 回答分三片发送，记忆里仍只有一条完整 assistant answer；
    5. 第二片发送失败后重试不重复第一片；
    6. 生成中收到新消息时，不改变已经发起的 turn。

**这个脚本把它们逐条变成断言** —— 而且全部**离线、不调 LLM、不花钱**。

跑法：  python verify_message_model.py
"""

from __future__ import annotations

import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

TMP_DIR = Path(tempfile.gettempdir()) / "scml_message_model_check"

_passed = 0
_failed = 0
_failures: list[str] = []

# 故障注入（供 tools/gate_selfcheck_message_model.py 用）
_INJECTIONS = {
    "no_dedup": lambda: _inject_no_dedup(),
    "append_to_generating": lambda: _inject_append_to_generating(),
    "chunk_not_idempotent": lambda: _inject_chunk_not_idempotent(),
    "max_window_resets": lambda: _inject_max_window_resets(),
    "composite_overwrites_raw": lambda: _inject_composite_overwrites_raw(),
    "multi_answer_per_turn": lambda: _inject_multi_answer_per_turn(),
    # ★ 话题线（第 42 节）
    "no_thread_migration": lambda: _inject_no_thread_migration(),
    "entities_allow_dup": lambda: _inject_entities_allow_dup(),
    "thread_id_dropped": lambda: _inject_thread_id_dropped(),
    "assign_thread_noop": lambda: _inject_assign_thread_noop(),
    # ★ 状态链（第 42 节补充）
    "append_state_always": lambda: _inject_append_state_always(),
    "no_states_migration": lambda: _inject_no_states_migration(),
    "load_all_states": lambda: _inject_load_all_states(),
    # ★ 状态检测 / 压缩摘要（§57）
    "state_only_categories": lambda: _inject_state_only_categories(),
    "compress_head_only": lambda: _inject_compress_head_only(),
    "no_negation_check": lambda: _inject_no_negation_check(),
    "compress_drops_header": lambda: _inject_compress_drops_header(),
    "compress_nested": lambda: _inject_compress_nested(),
    "compress_no_count": lambda: _inject_compress_no_count(),
    "expand_without_gate": lambda: _inject_expand_without_gate(),
    "expand_mixes_threads": lambda: _inject_expand_mixes_threads(),
}


def _inject_compress_drops_header() -> None:
    """压缩时把**表头也压掉** → 线认不出来了。"""
    from store import message_store as ms

    def patched(self, thread_id, *, keep_last=10, min_compress=10, preview=3):
        thread = self.get_thread(thread_id)
        if thread is None:
            raise ValueError(f"没有这条线：{thread_id}")
        chain = list(thread["states"])
        if len(chain) <= keep_last + min_compress:
            return False
        old = chain[:-keep_last]              # 故意连表头一起压
        kept = chain[-keep_last:]
        summary = f"（早期 {len(old)} 步：{'、'.join(old[:preview])}…）"
        new_chain = [summary] + kept
        with self._cursor() as conn:
            conn.execute(
                "UPDATE thread SET states = ? WHERE thread_id = ?",
                (__import__("json").dumps(new_chain, ensure_ascii=False), thread_id),
            )
        return True

    ms.MessageStore.compress_states = patched


def _inject_compress_nested() -> None:
    """让摘要**嵌套**（不剥掉旧摘要）→ 反复压缩越来越长。"""
    from store import message_store as ms

    def patched(self, thread_id, *, keep_last=10, min_compress=10, preview=3):
        thread = self.get_thread(thread_id)
        if thread is None:
            raise ValueError(f"没有这条线：{thread_id}")
        chain = list(thread["states"])
        if len(chain) <= 1:
            return False
        header, body = chain[0], chain[1:]
        if len(body) <= keep_last + min_compress:
            return False
        old = body[:-keep_last]
        kept = body[-keep_last:]
        summary = f"（早期 {len(old)} 步：{'、'.join(old[:preview])}…）"   # 不剥旧摘要
        new_chain = [header, summary] + kept
        with self._cursor() as conn:
            conn.execute(
                "UPDATE thread SET states = ? WHERE thread_id = ?",
                (__import__("json").dumps(new_chain, ensure_ascii=False), thread_id),
            )
        return True

    ms.MessageStore.compress_states = patched


def _inject_compress_no_count() -> None:
    """摘要只记**本次**条数，不累加 → 之前压掉的步数从记忆里消失。"""
    from store import message_store as ms

    def patched(self, thread_id, *, keep_last=10, min_compress=10, preview=3):
        thread = self.get_thread(thread_id)
        if thread is None:
            raise ValueError(f"没有这条线：{thread_id}")
        chain = list(thread["states"])
        if len(chain) <= 1:
            return False
        header, body = chain[0], chain[1:]
        if len(body) <= keep_last + min_compress:
            return False
        old = body[:-keep_last]
        kept = body[-keep_last:]
        plain = [x for x in old if not x.startswith(ms.STATE_SUMMARY_PREFIX)]
        summary = f"（早期 {len(old)} 步：{'、'.join(plain[:preview])}…）"   # 不累加
        new_chain = [header, summary] + kept
        with self._cursor() as conn:
            conn.execute(
                "UPDATE thread SET states = ? WHERE thread_id = ?",
                (__import__("json").dumps(new_chain, ensure_ascii=False), thread_id),
            )
        return True

    ms.MessageStore.compress_states = patched


def _inject_load_all_states() -> None:
    """`list_threads` 无条件加载所有线的状态链（每轮白解析一遍 JSON）。"""
    from store import message_store as ms

    original = ms.MessageStore.list_threads

    def patched(self, chat_id, *, with_states=False):
        return original(self, chat_id, with_states=True)

    ms.MessageStore.list_threads = patched


def _inject_append_state_always() -> None:
    """状态链不做"连续重复"去重 → 用户连说三句'还在准备'就堆三条。"""
    import json as _json

    from store import message_store as ms

    def patched(self, thread_id, label, *, detail=""):
        name = (str(label) or "").strip()
        if not name:
            return False
        existing = self.get_thread(thread_id)
        if existing is None:
            raise ValueError(f"没有这条线：{thread_id}")
        chain = list(existing["states"]) + [name]      # 故意不去重
        with self._cursor() as conn:
            conn.execute(
                "UPDATE thread SET states = ? WHERE thread_id = ?",
                (_json.dumps(chain, ensure_ascii=False), thread_id),
            )
        return True

    ms.MessageStore.append_state = patched


def _inject_no_states_migration() -> None:
    """只补 thread_id、**不补 states** → 老库的 thread 表永远没有状态链。"""
    from store import message_store as ms

    def patched(conn):
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(raw_message)")}
        if "thread_id" not in columns:
            conn.execute("ALTER TABLE raw_message ADD COLUMN thread_id TEXT")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_raw_thread ON raw_message(thread_id)"
        )

    ms.MessageStore._migrate = staticmethod(patched)


def _inject_no_thread_migration() -> None:
    """跳过迁移 → 老库没有 `thread_id` 列。"""
    from store import message_store as ms

    ms.MessageStore._migrate = staticmethod(lambda conn: None)


def _inject_entities_allow_dup() -> None:
    """实体允许重复累积 → 实体表会越长越脏。"""
    import json as _json

    from store import message_store as ms

    def patched(self, thread_id, names):
        existing = self.get_thread(thread_id)
        if existing is None:
            raise ValueError(f"没有这条线：{thread_id}")
        current = list(existing["entities"])
        added = [str(n).strip() for n in names if str(n).strip()]
        if added:
            with self._cursor() as conn:
                conn.execute(
                    "UPDATE thread SET entities = ? WHERE thread_id = ?",
                    (_json.dumps(current + added, ensure_ascii=False), thread_id),
                )
        return added

    ms.MessageStore.add_entities = patched


def _inject_thread_id_dropped() -> None:
    """`ingest` 忽略传进来的 `thread_id` → 消息永远归不到线。"""
    from store import message_store as ms

    original = ms.MessageStore.ingest

    def patched(self, **kwargs):
        kwargs["thread_id"] = None
        return original(self, **kwargs)

    ms.MessageStore.ingest = patched


def _inject_assign_thread_noop() -> None:
    """`assign_thread` 什么都不改（澄清后回填失效）。"""
    from store import message_store as ms

    ms.MessageStore.assign_thread = lambda self, message_ids, thread_id: 0


def _inject_no_dedup() -> None:
    """复现反例 3：去掉平台消息去重（重放会触发第二轮）。"""
    from store import message_store as ms

    original = ms.MessageStore.ingest

    def patched(self, **kwargs):
        # 把 platform_message_id 抹掉 → 唯一索引不起作用 → 每次都是新消息
        kwargs["platform_message_id"] = None
        return original(self, **kwargs)

    ms.MessageStore.ingest = patched


def _inject_append_to_generating() -> None:
    """复现反例 6：生成中的轮次也被追加（新消息改变了已发起的 turn）。"""
    from store import message_store as ms

    def patched(self, conn, chat_id, moment):
        row = conn.execute(
            """SELECT * FROM turn_envelope
               WHERE chat_id = ? AND status IN (?, ?)
               ORDER BY opened_at DESC LIMIT 1""",
            (chat_id, ms.TURN_AGGREGATING, ms.TURN_GENERATING),
        ).fetchone()
        if row is not None:
            return str(row["turn_id"])          # ← 不管什么状态都复用
        import uuid as _u
        turn_id = str(_u.uuid4())
        conn.execute(
            """INSERT INTO turn_envelope
               (turn_id, chat_id, message_ids, composite_text, opened_at, status)
               VALUES (?, ?, '[]', '', ?, ?)""",
            (turn_id, chat_id, ms._iso(moment), ms.TURN_AGGREGATING),
        )
        return turn_id

    ms.MessageStore._pick_open_turn = patched


def _inject_chunk_not_idempotent() -> None:
    """复现反例 5：分片不幂等（重试会重复登记/重复发送）。"""
    from store import message_store as ms

    def patched(self, answer_id, texts):
        import uuid as _u
        out = []
        with self._cursor() as conn:
            for index, text in enumerate(texts, start=1):
                chunk_id = str(_u.uuid4())
                conn.execute(
                    """INSERT INTO delivery_chunk
                       (id, answer_id, seq, text, send_status, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (chunk_id, answer_id, index, text, ms.CHUNK_PENDING, ms._iso()),
                )
                out.append({"chunk_id": chunk_id, "seq": index,
                            "status": ms.CHUNK_PENDING, "created": True})
        return out

    ms.MessageStore.add_chunks = patched


def _inject_max_window_resets() -> None:
    """复现"最大窗口被新消息重置"（用户一直说 → 永远不回）。"""
    import config as cfg
    from store import message_store as ms

    original = ms.MessageStore.should_close

    def patched(self, turn_id, *, now=None):
        import config as _c
        # 把最大窗口改成极大 → 只剩静默判据，等于"被重置"
        saved = _c.MESSAGE_MAX_WINDOW_S
        _c.MESSAGE_MAX_WINDOW_S = 10 ** 9
        try:
            return original(self, turn_id, now=now)
        finally:
            _c.MESSAGE_MAX_WINDOW_S = saved

    ms.MessageStore.should_close = patched


def _inject_composite_overwrites_raw() -> None:
    """复现反例 2 的反面：`composite_text` 覆盖掉原文（原文丢了）。"""
    from store import message_store as ms

    def patched(self, turn_id):
        text = "（被覆盖成一个统一的问题，原文没了）"
        with self._cursor() as conn:
            # ← 故意把 raw_message 也改掉：这就是"覆盖原文"
            conn.execute(
                "UPDATE raw_message SET text_raw = ? WHERE turn_id = ?",
                (text, turn_id),
            )
            conn.execute(
                "UPDATE turn_envelope SET composite_text = ? WHERE turn_id = ?",
                (text, turn_id),
            )
        return text

    ms.MessageStore.composite_text = patched


def _inject_multi_answer_per_turn() -> None:
    """复现反例 4 的反面：一轮能写多条回答（分片发送变成多条记忆）。"""
    from store import message_store as ms

    original = ms.MessageStore.add_answer

    def patched(self, turn_id, full_text, **kwargs):
        import uuid as _u
        answer_id = str(_u.uuid4())
        with self._cursor() as conn:
            conn.execute(
                """INSERT INTO answer
                   (answer_id, turn_id, full_text, model, persona_id, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (answer_id, turn_id, full_text, kwargs.get("model", ""),
                 kwargs.get("persona_id", ""), ms._iso()),
            )
        return {"answer_id": answer_id, "created": True, "full_text": full_text}

    ms.MessageStore.add_answer = patched




def _inject_expand_without_gate() -> None:
    """判不到线也**硬展开**（不检查 route 的结论）→ "数学好难"会带出某公司。"""
    from memory import message_model as mm

    def patched(store, chat_id, query, *, per_thread=10):
        if store is None or not (query or "").strip():
            return []
        threads = store.list_threads(chat_id)
        if not threads:
            return []
        # 故意不判断归属，直接用当前主线
        active = store.active_thread(chat_id) or threads[0]["thread_id"]
        return store.messages_of_thread(active, limit=per_thread, newest_first=True)

    mm.expand_for_query = patched


def _inject_expand_mixes_threads() -> None:
    """定向后**不过滤别的线** → 锚点线的整条链里混进别线的消息。"""
    from memory import message_model as mm

    def patched(store, chat_id, query, *, per_thread=10):
        if store is None or not (query or "").strip():
            return []
        out = []
        for t in store.list_threads(chat_id):
            out.extend(store.messages_of_thread(
                t["thread_id"], limit=per_thread, newest_first=True))
        return out

    mm.expand_for_query = patched

def _inject_state_only_categories() -> None:
    """状态检测**只用固定 7 类**，不做完成态动作提取。

    这就是修之前的样子 —— 实测召回率 0/10（补完了/摆好了 全漏）。

    ⚠️ 改 detect_action_state 而不是 detect_state：
    测试里是 rom ... import detect_state，改模块属性不影响已绑定的名字；
    而 detect_state 内部是模块全局查找 detect_action_state，所以改它有效。
    这个坑第 44 节踩过一次。
    """
    from memory import thread_title as tt

    tt.detect_action_state = lambda content: ""


def _inject_compress_head_only() -> None:
    """压缩摘要**只取开头几个**（不回中段和末段）。

    这就是修之前的样子 —— 压 25 步和压 10 步的摘要文字几乎一样。
    """
    import json as _json

    from store import message_store as ms

    def patched(self, thread_id, *, keep_last=10, min_compress=10, preview=3):
        thread = self.get_thread(thread_id)
        if thread is None:
            raise ValueError(f"没有这条线：{thread_id}")
        chain = list(thread["states"])
        if len(chain) <= 1:
            return False
        header, body = chain[0], chain[1:]
        if len(body) <= keep_last + min_compress:
            return False
        old = body[:-keep_last]
        kept = body[-keep_last:]
        plain = [x for x in old if not x.startswith(ms.STATE_SUMMARY_PREFIX)]
        shown = plain[:preview]                     # ← 只取开头
        summary = f"（早期 {len(old)} 步：{'、'.join(shown)}…）"
        new_chain = [header, summary] + kept
        with self._cursor() as conn:
            conn.execute(
                "UPDATE thread SET states = ? WHERE thread_id = ?",
                (_json.dumps(new_chain, ensure_ascii=False), thread_id),
            )
        return True

    ms.MessageStore.compress_states = patched


def _inject_no_negation_check() -> None:
    """去掉否定词检查 → "算了不发了" 会被判成 "已投递"。

    ⚠️ 这是 AI 用户跑出来的真实误判（§58）。
    改 `NEGATORS` 能生效，因为 `detect_status` / `detect_action_state`
    都是模块全局查找它。
    """
    from memory import thread_title as tt

    tt.NEGATORS = ()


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


def reset_tmp() -> None:
    import time as _t

    if not TMP_DIR.exists():
        TMP_DIR.mkdir(parents=True)
        return
    last_error: Exception | None = None
    for _ in range(5):
        try:
            shutil.rmtree(TMP_DIR)
            TMP_DIR.mkdir(parents=True)
            return
        except PermissionError as exc:
            last_error = exc
            _t.sleep(0.3)
    raise RuntimeError(
        f"测试临时目录删不掉：{TMP_DIR}｜{last_error}"
        "　—— 多半是还有未关闭的 SQLite 连接（Windows 会锁库）。绝不能静默继续。"
    )


def _db(name: str) -> Path:
    return TMP_DIR / f"{name}.db"


def main() -> int:
    reset_tmp()
    if _INJECTED:
        print(f"（故障注入已生效：{_INJECTED} —— 本次理应报错）")

    import config
    from store.message_store import (
        CHUNK_PENDING, CHUNK_SENT, INGEST_APPENDED, INGEST_DUPLICATE,
        INGEST_NEW_TURN, TURN_AGGREGATING, TURN_ANSWERED, TURN_GENERATING,
        MessageStore, split_into_chunks,
    )

    base = datetime(2026, 10, 17, 12, 0, 0, tzinfo=timezone.utc)

    # ============================================================ 反例 1 + 2
    section("反例 1 + 2：三条连续输入只触发一次回答；原始三条都可回溯")

    store = MessageStore(_db("basic"))
    chat = "chat-a"
    r1 = store.ingest(chat_id=chat, text="我在复习概率论", platform_message_id="p1",
                      received_at=base)
    check("第一条 → 开新轮次", r1["action"] == INGEST_NEW_TURN, str(r1["action"]))
    check("轮次状态是 aggregating（**还没交给模型**）",
          r1["status"] == TURN_AGGREGATING, str(r1["status"]))

    r2 = store.ingest(chat_id=chat, text="特别是贝叶斯公式那块",
                      platform_message_id="p2", received_at=base + timedelta(seconds=1))
    r3 = store.ingest(chat_id=chat, text="老是搞混", platform_message_id="p3",
                      received_at=base + timedelta(seconds=2))
    check("第二、三条 → **追加**到同一轮次",
          r2["action"] == INGEST_APPENDED and r3["action"] == INGEST_APPENDED,
          f"{r2['action']} / {r3['action']}")
    check("三条共用同一个 turn_id",
          r1["turn_id"] == r2["turn_id"] == r3["turn_id"])
    check("★ 三条都只写消息、**没有任何地方调模型**（轮次还在聚合）",
          store.get_turn(r1["turn_id"])["status"] == TURN_AGGREGATING)
    check("★ 原始三条都可回溯（反例 2）",
          [m["text_raw"] for m in store.messages_of_turn(r1["turn_id"])]
          == ["我在复习概率论", "特别是贝叶斯公式那块", "老是搞混"],
          str([m["text_raw"] for m in store.messages_of_turn(r1["turn_id"])]))

    # 静默窗口没到 → 不关
    d0 = store.should_close(r1["turn_id"], now=base + timedelta(seconds=2.1))
    check("静默窗口没到 → 还不该关（not_yet）",
          not d0["should_close"], f"{d0['reason']} silent={d0['elapsed_silent']}")
    # 静默窗口到了 → 关
    d1 = store.should_close(r1["turn_id"], now=base + timedelta(seconds=5))
    check("★ 静默窗口到了 → 该关（用户说完了）",
          d1["should_close"] and d1["reason"] == "silent_elapsed",
          f"{d1['reason']} silent={d1['elapsed_silent']}")

    composite = store.close_turn(r1["turn_id"], now=base + timedelta(seconds=5))
    check("★ 关闭时得到**一个完整意图**（三条拼一起）",
          "概率论" in composite and "贝叶斯" in composite and "搞混" in composite,
          repr(composite[:60]))
    check("★ 关闭后状态转 generating（已交给模型）",
          store.get_turn(r1["turn_id"])["status"] == TURN_GENERATING)
    check("★★ 关闭**没有改掉原文**（composite 是另一份，不是覆盖）",
          [m["text_raw"] for m in store.messages_of_turn(r1["turn_id"])]
          == ["我在复习概率论", "特别是贝叶斯公式那块", "老是搞混"],
          "原文被覆盖了 —— 那就变成「合并 L0」了")

    # ============================================================ 反例 3
    section("反例 3：同一 platform message 重放 → 不触发第二轮")

    dup = store.ingest(chat_id=chat, text="我在复习概率论", platform_message_id="p1",
                       received_at=base + timedelta(seconds=6))
    check("★★ 重放被识别为 duplicate", dup["action"] == INGEST_DUPLICATE,
          str(dup["action"]))
    check("★ 重放**没有**产生新的原始消息行",
          store.counts()["raw_message"] == 3,
          f"实际 {store.counts()['raw_message']} 条（应为 3）")
    check("★ 重放没有新建轮次（轮次表仍是 1 行）",
          store.counts()["turn_envelope"] == 1,
          f"实际 {store.counts()['turn_envelope']} 行")

    # 无 platform id 的消息不去重（没法判重，这是诚实的）——
    # 但**必须开新一轮**，否则它会插进"正在生成的轮次"里
    before = store.counts()["raw_message"]
    away = store.ingest(chat_id=chat, text="没带平台 id 的消息",
                        received_at=base + timedelta(minutes=5))
    check("（现状说明）没带 platform_message_id 的消息无法去重",
          store.counts()["raw_message"] == before + 1,
          f"实际 {store.counts()['raw_message']}（原 {before}）")
    check("★ 但它是新的一轮（隔了 5 分钟，不该拼回上一轮）",
          away["action"] == INGEST_NEW_TURN and away["turn_id"] != r1["turn_id"],
          f"action={away['action']}")

    # ============================================================ 反例 4
    section("反例 4：回答分三片发送，记忆里仍只有**一条**完整回答")

    answer_text = ("第一段：先化简再代入。\n\n"
                   "第二段：能约分的先约掉。\n\n"
                   "第三段：实在不行换等价量。")
    add = store.add_answer(r1["turn_id"], answer_text, model="deepseek-flash")
    check("写入了完整回答", add["created"] is True)
    chunks = split_into_chunks(answer_text)
    check("按空行切成 3 片", len(chunks) == 3, f"实际 {len(chunks)} 片")
    check("★ 分片拼起来**等于**完整回答（没丢字）",
          "\n\n".join(chunks) == answer_text, "分片和原文不一致")

    registered = store.add_chunks(add["answer_id"], chunks)
    check("登记了 3 个分片", len(registered) == 3)
    check("★★ 一轮只有**一条**回答（反例 4 的核心）",
          len(store.chunks_of_answer(add["answer_id"])) == 3
          and store.get_answer(r1["turn_id"])["full_text"] == answer_text)
    check("一轮回答表只有 1 行（分片不是记忆）",
          store.counts()["answer"] == 1, f"实际 {store.counts()['answer']} 行")
    check("写回答后轮次状态转 answered",
          store.get_turn(r1["turn_id"])["status"] == TURN_ANSWERED)

    # 重复调用 add_answer 必须幂等（不许产出第二条）
    again = store.add_answer(r1["turn_id"], "另一段不同的回答")
    check("★★ 重复写同一轮的回答 → 返回原来那条，不新建",
          again["created"] is False and again["answer_id"] == add["answer_id"],
          f"created={again['created']}")
    check("回答表仍然只有 1 行", store.counts()["answer"] == 1,
          f"实际 {store.counts()['answer']} 行")

    # ============================================================ 反例 5
    section("反例 5：第二片失败后重试 → 不重复第一片")

    first, second, third = store.chunks_of_answer(add["answer_id"])
    store.mark_chunk(first["id"], status=CHUNK_SENT, platform_message_id="sent-1")
    store.mark_chunk(second["id"], status="failed", error="网络抖了一下")
    # ⚠️ 第 3 片**从来没发过**，所以它当然也在待发里 —— 我原来的断言
    #    写"只有第 2 片待发"是错的（那是把"没发过"和"发失败"混为一谈了）。
    pending = store.pending_chunks(add["answer_id"])
    check("★ 待发的跳过**已成功**的第 1 片（1 不在里面）",
          [c["seq"] for c in pending] == [2, 3],
          f"实际 {[c['seq'] for c in pending]}")
    check("★ 重发时按 seq 升序（先补第 2 片）",
          pending[0]["id"] == second["id"])

    # 重试第 2 片成功
    store.mark_chunk(second["id"], status=CHUNK_SENT, platform_message_id="sent-2")
    left = store.pending_chunks(add["answer_id"])
    check("★ 重试后只剩从没发过的第 3 片",
          [c["seq"] for c in left] == [3], f"实际 {[c['seq'] for c in left]}")

    # 第 3 片也发出去
    store.mark_chunk(third["id"], status=CHUNK_SENT, platform_message_id="sent-3")
    check("★ 三片都发完 → 无待发分片", store.pending_chunks(add["answer_id"]) == [])
    final = store.chunks_of_answer(add["answer_id"])
    check("★ 分片没有变多（3 片还是 3 片）", len(final) == 3, f"实际 {len(final)} 片")
    check("★ 第 1 片的平台 id 没被第 2 片覆盖",
          final[0]["platform_message_id"] == "sent-1",
          f"实际 {final[0]['platform_message_id']}")

    # 幂等：重复登记同一批分片不产生新行
    store.add_chunks(add["answer_id"], chunks)
    check("★★ 重复登记同一批分片 → 不产生新行（幂等）",
          len(store.chunks_of_answer(add["answer_id"])) == 3,
          f"实际 {len(store.chunks_of_answer(add['answer_id']))} 片")

    # ============================================================ 反例 6
    section("反例 6：生成中收到新消息 → 不改变已发起的轮次")

    # 新开一个 chat，跑一遍完整流程
    store2 = MessageStore(_db("gen"))
    c2 = "chat-b"
    a = store2.ingest(chat_id=c2, text="帮我看看这道题", platform_message_id="q1",
                      received_at=base)
    store2.close_turn(a["turn_id"], now=base + timedelta(seconds=3))
    check("第一条轮次已进入 generating",
          store2.get_turn(a["turn_id"])["status"] == TURN_GENERATING)

    # 生成期间用户又发了一条
    b = store2.ingest(chat_id=c2, text="哦对我还想问另一个", platform_message_id="q2",
                      received_at=base + timedelta(seconds=4))
    check("★★ 生成中来的消息**开了新一轮**，没有拼进上一轮",
          b["action"] == INGEST_NEW_TURN and b["turn_id"] != a["turn_id"],
          f"action={b['action']} 同一轮={b['turn_id'] == a['turn_id']}")
    check("★ 上一轮的消息数没有被改变（仍是 1 条）",
          len(store2.messages_of_turn(a["turn_id"])) == 1,
          f"实际 {len(store2.messages_of_turn(a['turn_id']))} 条")
    check("★ 上一轮的 composite_text 也没被改变",
          "哦对" not in (store2.composite_text(a["turn_id"]) or ""))
    check("新一轮的状态是 aggregating",
          store2.get_turn(b["turn_id"])["status"] == TURN_AGGREGATING)

    # ============================================================ 最大窗口
    section("最大窗口：用户一直说，也不许永远不回（CSMA/CA 的「放弃等待」）")

    store3 = MessageStore(_db("maxwin"))
    c3 = "chat-c"
    t = store3.ingest(chat_id=c3, text="第一句", platform_message_id="m1",
                      received_at=base)
    # 每 1 秒发一条（都在静默窗口内），一直到总时长超过最大窗口
    for i in range(2, 12):
        store3.ingest(chat_id=c3, text=f"第{i}句", platform_message_id=f"m{i}",
                      received_at=base + timedelta(seconds=i - 1))
    last_at = base + timedelta(seconds=10)      # 最后一条在 t=10s
    d = store3.should_close(t["turn_id"], now=last_at + timedelta(seconds=1))
    check("★★ 静默窗口没到，但**总时长超了** → 也该关（不许无限等）",
          d["should_close"] and d["reason"] == "max_window",
          f"reason={d['reason']} total={d['elapsed_total']} silent={d['elapsed_silent']}")
    check("★ 静默窗口确实会被新消息重置（这是它的本职）",
          d["elapsed_silent"] < config.MESSAGE_SILENT_WINDOW_S,
          f"silent={d['elapsed_silent']}（应小于 {config.MESSAGE_SILENT_WINDOW_S}）")
    check("★ 最大窗口**不重置**（从第一条起算）",
          d["elapsed_total"] >= config.MESSAGE_MAX_WINDOW_S,
          f"total={d['elapsed_total']}")

    # ============================================================ 分片切分
    section("分片切分（纯函数）：按空行 → 再按句号 → 最后硬切")

    check("空文本 → 0 片", split_into_chunks("") == [])
    check("单段 → 1 片", split_into_chunks("就一句话。") == ["就一句话。"])
    check("空行分段优先",
          len(split_into_chunks("甲\n\n乙\n\n丙")) == 3)
    long_para = "这句话比较长。" * 30          # 240 字
    pieces = split_into_chunks(long_para, max_chars=50)
    check("★ 超长段落会被切开（不丢字）",
          "".join(pieces) == long_para, f"拼回来不一致，{len(pieces)} 片")
    check("★ 每片都不超上限",
          all(len(p) <= 50 for p in pieces),
          f"最长的 {max(len(p) for p in pieces)} 字")
    no_punct = "啊" * 200
    hard = split_into_chunks(no_punct, max_chars=50)
    check("★ 没有标点的超长文本也能硬切（4 片）",
          len(hard) == 4 and "".join(hard) == no_punct, f"实际 {len(hard)} 片")

    # ============================================================ 话题线
    section("★ 话题线（第 42 节）：主线 / 支线 / 实体累积 / 澄清回填")

    store4 = MessageStore(_db("threads"))
    c4 = "chat-thread"

    # ---- 建线
    t_yushu = store4.create_thread(c4, title="某公司申请", entities=["某公司"])
    t_kaoyan = store4.create_thread(c4, title="考研", entities=["考研"])
    check("★ 建了两条线", len(store4.list_threads(c4)) == 2,
          f"实际 {[t['title'] for t in store4.list_threads(c4)]}")
    check("线里带实体", store4.get_thread(t_yushu)["entities"] == ["某公司"],
          str(store4.get_thread(t_yushu)["entities"]))

    # ---- 主线（圆心）
    check("一开始没有主线", store4.active_thread(c4) is None)
    store4.set_active_thread(c4, t_yushu)
    check("★ 设置了主线（= git checkout）", store4.active_thread(c4) == t_yushu)
    store4.set_active_thread(c4, t_kaoyan)
    check("★ 能切主线（用户主动提及时）", store4.active_thread(c4) == t_kaoyan)

    # ---- 实体累积：只增不减
    added = store4.add_entities(t_yushu, ["天才少年计划", "某公司"])
    check("★ 实体累积只加新的（'某公司'已有，不重复加）",
          added == ["天才少年计划"], f"实际新增 {added}")
    check("累积后实体表是两条", len(store4.get_thread(t_yushu)["entities"]) == 2,
          str(store4.get_thread(t_yushu)["entities"]))
    check("★ 重复加同一个实体 → 不新增",
          store4.add_entities(t_yushu, ["某公司"]) == [])

    # ---- ingest 带 thread_id
    r = store4.ingest(chat_id=c4, text="某公司那边有消息了",
                      platform_message_id="t1", received_at=base, thread_id=t_yushu)
    check("★ ingest 支持 thread_id", r.get("thread_id") == t_yushu, str(r))
    check("★ 消息落库时带上了 thread_id",
          store4.messages_of_thread(t_yushu)[0]["text_raw"] == "某公司那边有消息了")

    # ---- 判不出来时 thread_id=None，消息照样落库（不阻塞）
    r2 = store4.ingest(chat_id=c4, text="那个计划怎么样了",
                       platform_message_id="t2", received_at=base + timedelta(seconds=1))
    check("★★ 判不出归属时 thread_id 可是 None，但**消息必须落库**",
          r2.get("thread_id") is None
          and store4.counts()["raw_message"] >= 2,
          f"实际 thread_id={r2.get('thread_id')}，消息数={store4.counts()['raw_message']}")

    # ---- 澄清后回填
    changed = store4.assign_thread([r2["message_id"]], t_yushu)
    check("★★ 澄清后能把消息回填到正确的线（assign_thread）",
          changed == 1 and len(store4.messages_of_thread(t_yushu)) == 2,
          f"改了 {changed} 条；线里现有 {len(store4.messages_of_thread(t_yushu))} 条")

    # ---- 约束：不能把线切到别的 chat
    other_chat_t = store4.create_thread("chat-other", title="别的会话")
    try:
        store4.set_active_thread(c4, other_chat_t)
        check("★ 不能把别的 chat 的线设成本 chat 的主线", False, "居然通过了")
    except ValueError:
        check("★ 不能把别的 chat 的线设成本 chat 的主线", True)

    # ---- 迁移：老库没有 thread_id 列时要能补上
    legacy_db = _db("thread_legacy")
    raw = sqlite3.connect(str(legacy_db))
    raw.execute(
        """CREATE TABLE raw_message (
               id TEXT PRIMARY KEY, platform_message_id TEXT, chat_id TEXT NOT NULL,
               sender TEXT NOT NULL, text_raw TEXT NOT NULL, text_normalized TEXT,
               received_at TEXT NOT NULL, sequence INTEGER, turn_id TEXT,
               reply_to_chunk_id TEXT, meta TEXT)"""
    )
    raw.execute("INSERT INTO raw_message (id, chat_id, sender, text_raw, received_at) "
                "VALUES ('old1','c','user','老库的一条','2026-10-01T00:00:00')")
    raw.commit()
    raw.close()

    legacy = MessageStore(legacy_db)
    with legacy._cursor() as conn:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(raw_message)")}
    check("★★ 老库被自动补上 thread_id 列（迁移生效）", "thread_id" in cols,
          f"实际列 {sorted(cols)}")
    check("★★ 补列没有丢数据", legacy.counts()["raw_message"] == 1,
          f"实际 {legacy.counts()['raw_message']} 条")

    # ============================================================ 状态链
    section("★ 状态链（第 42 节补充）：表头稳定 + 状态只增不减")

    store5 = MessageStore(_db("states"))
    c5 = "chat-states"
    t5 = store5.create_thread(
        c5, title="某公司·天才少年", entities=["某公司"],
        states=["某公司天才少年计划"],
    )
    check("★ 建线时能带初始状态链", store5.get_states(t5) == ["某公司天才少年计划"],
          str(store5.get_states(t5)))

    added = store5.append_state(t5, "已发邮件")
    check("★ 能追加状态", added is True, f"实际 {added}")
    check("追加后链长 2", len(store5.get_states(t5)) == 2, str(store5.get_states(t5)))

    added = store5.append_state(t5, "已发邮件")
    check("★★ 连续重复的状态**不加**（用户连说三句'还在准备'不该堆三条）",
          added is False and len(store5.get_states(t5)) == 2,
          f"实际 added={added} 链={store5.get_states(t5)}")

    store5.append_state(t5, "某公司要求补充文档")
    store5.append_state(t5, "已提交文档")
    chain = store5.get_states(t5)
    check("★★ 表头**永远不变**（states[0] 始终是这条线是什么）",
          chain[0] == "某公司天才少年计划", f"实际 {chain}")
    check("★ 当前状态 = 链尾", chain[-1] == "已提交文档", f"实际 {chain}")
    check("★ 完整链能表达发展过程",
          chain == ["某公司天才少年计划", "已发邮件", "某公司要求补充文档", "已提交文档"],
          f"实际 {chain}")

    # 状态链是**只增不减**的（删了就丢逻辑链）
    check("★★ 状态链只增不减（没有任何删除状态的接口暴露）",
          not hasattr(store5, "remove_state") and not hasattr(store5, "delete_state"))

    # ---- list_threads 的加载策略（性能）
    #
    # ⚠️ 这条断言防的是"好心人顺手把它改回去"：
    #    每轮判断归属都会调 list_threads，如果顺便把所有线的 states JSON
    #    都解析一遍，那是纯浪费（100 条线 × 50 状态实测多 1.1 ms/次）。
    check("★ list_threads **默认不加载** states（states is None，不是 []）",
          store5.list_threads(c5)[0]["states"] is None,
          f"实际 {store5.list_threads(c5)[0]['states']}")
    check("★ list_threads(with_states=True) 时才加载",
          store5.list_threads(c5, with_states=True)[0]["states"] == chain,
          str(store5.list_threads(c5, with_states=True)[0]["states"]))
    check("★ get_thread **总是**加载 states（排查要看全）",
          store5.get_thread(t5)["states"] == chain,
          str(store5.get_thread(t5)["states"]))

    # ---- 状态链压缩（用户："逻辑链太长了肯定是要截断的"）
    #
    # 压缩的安全性来自：原文（raw_message）永不删，长期记忆兜底。
    store6 = MessageStore(_db("compress"))
    c6 = "chat-compress"
    t6 = store6.create_thread(c6, title="某公司", states=["某公司计划"])
    for i in range(25):
        store6.append_state(t6, f"状态{i:02d}")

    check("★ 链不够长时不压（min_compress 生效）",
          store6.compress_states(t6, keep_last=8, min_compress=100) is False)
    check("压缩前 26 个节点", len(store6.get_states(t6)) == 26,
          str(len(store6.get_states(t6))))

    did = store6.compress_states(t6, keep_last=8, min_compress=8)
    after = store6.get_states(t6)
    check("★★ 压缩生效", did is True)
    check("★★ 压完链变短（10 个节点）", len(after) == 10, f"实际 {len(after)}")
    check("★★ **表头不变**（压掉了线就认不出来了）",
          after[0] == "某公司计划", f"实际 {after[0]!r}")
    check("★ 尾部保留原样（近期进展不压）",
          after[-3:] == ["状态22", "状态23", "状态24"], str(after[-3:]))
    check("★ 摘要节点以固定前缀开头（可识别）",
          after[1].startswith("（早期"), f"实际 {after[1]!r}")

    # 反复压缩：不嵌套、步数累计
    for i in range(20):
        store6.append_state(t6, f"新{i:02d}")
    store6.compress_states(t6, keep_last=8, min_compress=8)
    twice = store6.get_states(t6)
    check("★★ 反复压缩**不产生嵌套摘要**（摘要里不再出现'（早期'）",
          twice[1].count("（早期") == 1, f"实际 {twice[1]!r}")
    check("★★ 步数**累计**（17 + 12 + 8 = 37，不是只剩最后一次的 21）",
          "早期 37 步" in twice[1], f"实际 {twice[1]!r}")
    check("★★ 反复压缩后链长仍受控", len(twice) == 10, f"实际 {len(twice)}")
    check("★★ 反复压缩后表头仍然不变", twice[0] == "某公司计划", f"实际 {twice[0]!r}")

    # 参数保护
    try:
        store6.compress_states(t6, keep_last=0)
        check("keep_last=0 必须报错", False, "居然通过了")
    except ValueError:
        check("keep_last=0 必须报错", True)

    # 老库的 thread 表也要补 states 列
    legacy_thread_db = _db("thread_legacy2")
    raw2 = sqlite3.connect(str(legacy_thread_db))
    raw2.execute(
        """CREATE TABLE thread (
               thread_id TEXT PRIMARY KEY, chat_id TEXT NOT NULL,
               title TEXT NOT NULL DEFAULT '', entities TEXT NOT NULL DEFAULT '[]',
               status TEXT NOT NULL DEFAULT 'active',
               created_at TEXT NOT NULL, updated_at TEXT NOT NULL, meta TEXT)"""
    )
    raw2.execute(
        "INSERT INTO thread (thread_id, chat_id, title, created_at, updated_at) "
        "VALUES ('old-t','c','老线','2026-10-01T00:00:00','2026-10-01T00:00:00')"
    )
    raw2.commit()
    raw2.close()

    legacy2 = MessageStore(legacy_thread_db)
    with legacy2._cursor() as conn:
        thread_cols = {row["name"] for row in conn.execute("PRAGMA table_info(thread)")}
    check("★★ 老库的 thread 表被自动补上 states 列（迁移生效）",
          "states" in thread_cols, f"实际列 {sorted(thread_cols)}")
    check("补列后老线能正常读（空链，不崩）", legacy2.get_states("old-t") == [],
          str(legacy2.get_states("old-t")))

    # ============================================================ 状态检测
    section("★ 状态检测：固定类别 + 完成态动作（实测 0/10 → 6/9）")

    from memory.thread_title import detect_action_state, detect_state

    # 固定类别（高精度）
    check("固定类别仍可用（'某公司回复说…' → 已回复）",
          detect_state("某公司回复说让我补充文档") == "已回复",
          f"实际 {detect_state('某公司回复说让我补充文档')!r}")

    # ★ 完成态动作：这是这次加的（固定 7 类召回率太低，实测 0/10）
    cases = [
        ("数据那块我刚补完了", "补完了"),
        ("袜子我摆好了", "摆好了"),
        ("我已经把申请书交上去了", "交上去了"),
        ("翻到了 通知群消息太多了", "翻到了"),
    ]
    for sentence, expect in cases:
        got = detect_action_state(sentence)
        check(f"★★ 「{sentence[:12]}」→ 提取「{expect}」", got == expect, f"实际 {got!r}")

    # ★★ 保守：不该提取的**不许提取**
    check("★★ '翻了一下' 是动作不是完成 → 不提取",
          detect_action_state("耳塞我翻了一下 只找到一只") == "",
          f"实际 {detect_action_state('耳塞我翻了一下 只找到一只')!r}")
    check("★★ '了解' 不是完成标记 → 不提取",
          detect_action_state("我想了解一下这个") == "",
          f"实际 {detect_action_state('我想了解一下这个')!r}")
    check("★ '还没人报' 不是完成 → 不提取",
          detect_action_state("风扇好像还没人报") == "",
          f"实际 {detect_action_state('风扇好像还没人报')!r}")
    # ★★ 否定句不算完成（AI 用户跑出来的真误判）
    #
    # "算了不发了" 原来被判成 "已投递"（"发了" 命中固定类别）。
    # 修法：命中位置往前 2 字内有否定词就跳过。
    for sentence in ("算了不发了 估计我这边网也不行", "还没找到", "没买成"):
        check(f"★★ 否定句「{sentence[:10]}」不算完成",
              detect_state(sentence) == "", f"实际 {detect_state(sentence)!r}")

    # ★ 词表补充后能提了（"拆完了""拍好了" 原来一个都提不出来）
    check("★ '拆完了' 能提取（新补的动词）",
          detect_action_state("拆完了 还行") == "拆完了",
          f"实际 {detect_action_state('拆完了 还行')!r}")
    check("★ '拍好了' 能提取",
          detect_action_state("拍好了发你了 有点糊") == "拍好了",
          f"实际 {detect_action_state('拍好了发你了 有点糊')!r}")
    check("★ 时间信息不当状态（'截止日期是下周三'）",
          detect_state("截止日期是下周三") == "",
          f"实际 {detect_state('截止日期是下周三')!r}")

    # ============================================================ 压缩摘要
    section("★★ 压缩摘要取**首中尾**（不是只取开头）")

    store8 = MessageStore(_db("compress_head"))
    c8 = "chat-compress-head"
    STEPS = ["打算申请", "看了报名条件", "开始补项目", "项目做了一半", "遇到环境问题",
             "环境配好了", "跑了第一个demo", "写了材料初稿", "找人看了一下", "改了三版",
             "发了申请书", "等回复", "某公司说要补文档", "整理了项目截图", "补了数据",
             "又改了一轮", "提交了文档", "等通知", "催了一次", "说到下周三"]
    t8 = store8.create_thread(c8, title="某公司申请", states=["某公司申请"])
    for step in STEPS:
        store8.append_state(t8, step)
    store8.compress_states(t8, keep_last=5, min_compress=5)
    chain8 = store8.get_states(t8)
    summary8 = chain8[1]
    check("★★ 摘要里能看到**开头的**（打算申请）",
          "打算申请" in summary8, summary8)
    # ⚠️ 首中尾是**固定位置**（0 / 中 / 末），所以"发了申请书"（index 10）
    #    不在里面 —— 这不是 bug，是规则版的限制：**它不知道哪个节点重要**。
    #    （见 决策记录.md §57 的"关键节点可能被压掉"那条。）
    check("★★ 摘要里能看到**中间的**（plain[len//2]）",
          "写了材料初稿" in summary8, summary8)
    check("★★ 摘要里能看到**末尾的**（被压掉那段的最后一条）",
          "补了数据" in summary8, summary8)
    check("★ 摘要用 ' … ' 分隔（不再用 '、'）", " … " in summary8, summary8)

    # ============================================================ 定向取链
    section("★ 定向展开：先判线再取整条链（实测逼出来的）")

    from memory.message_model import expand_for_query

    store7 = MessageStore(_db("expand"))
    t7 = store7.create_thread("c7", title="某公司申请", entities=["某公司"])
    CHAIN = ["听说某公司天才少年计划", "看报名条件", "补强化学习项目", "写好材料", "发了申请书"]
    for i, text in enumerate(CHAIN):
        store7.ingest(chat_id="c7", text=text, platform_message_id=f"e{i}",
                      thread_id=t7)
    k7 = store7.create_thread("c7", title="考研", entities=["考研"])
    store7.ingest(chat_id="c7", text="我在复习数学", platform_message_id="ek0",
                  thread_id=k7)
    store7.set_active_thread("c7", t7)

    hits = expand_for_query(store7, "c7", "某公司那个申请到哪一步了", per_thread=10)
    check("★★ 定向成功 → 取到**整条链**（5 条，问'到哪一步了'需要全部）",
          len(hits) == 5, f"实际 {len(hits)} 条")
    check("★★ **不混入别的线**（'我在复习数学'不该出现）",
          all("复习" not in h["text_raw"] for h in hits),
          str([h["text_raw"] for h in hits]))

    none_hits = expand_for_query(store7, "c7", "数学好难", per_thread=10)
    check("★★ 判不到线 → **不展开**（0 条，不硬带某公司）",
          none_hits == [], f"实际 {len(none_hits)} 条")

    check("★ store=None → 空列表，不崩",
          expand_for_query(None, "c7", "随便") == [])
    check("★ 空查询 → 空列表",
          expand_for_query(store7, "c7", "   ") == [])
    # ============================================================ 汇总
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
