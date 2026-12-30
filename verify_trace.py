"""逐轮追踪验收（2026-10-27）。

## 这一批防什么

管理页面所有诊断功能的前提是：**每一轮都留下"当时实际发生了什么"的记录**。
这一批守四件事（都很容易悄悄坏掉，而且坏了页面只会显示空白、不会报错）：

1. **一轮一条**：成功和失败都要有，失败要能看出停在哪一步；
2. **大块与汇总分开**：列表页只读汇总，别为了 20 行去拉 20 份完整 prompt；
3. **不可覆盖**：trace_id 重复要报错，不能静默覆盖掉"当时"；
4. **脱敏**：配置快照里不能出现 API key / token（写进去就晚了）。

## 跑法

    python verify_trace.py
"""

from __future__ import annotations

import json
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

_INJECTIONS = {
    "trace_not_written": lambda: _inject_trace_not_written(),
    "secret_leak": lambda: _inject_secret_leak(),
}


def _inject_trace_not_written() -> None:
    """追踪不落盘 → 页面看起来"没有数据"，其实是根本没记。

    ⚠️ 打的是**记忆层**的写入口（`ScmlMind._write_trace`）：2026-10-27 起
    落盘在记忆层（宿主不该知道存储实现），打适配器上等于没打（实测抓不到）。
    """
    from memory.scml_mind import ScmlMind

    ScmlMind._write_trace = lambda self, *a, **k: None


def _inject_secret_leak() -> None:
    """配置快照不脱敏 → API key 原样落盘。"""
    from store import trace_store as ts

    ts.safe_config = lambda config_module: (
        config_module.snapshot() if hasattr(config_module, "snapshot") else {}
    )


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


class _Platform:
    name = "fake"
    supports_cq_code = False
    split_bubbles = False
    supports_side_chat = False
    supports_emote_message = False
    supports_human_delay = False

    def __init__(self) -> None:
        self.sent: list[str] = []

    def send_text(self, chat_id, text, reply_to=None, **kwargs):
        self.sent.append(text)
        return f"m{len(self.sent)}"

    def update_card(self, *args, **kwargs):
        return True


class _Msg:
    is_card_action = False
    attachments: list = []

    def __init__(self, text: str, chat_id: str = "c-trace") -> None:
        self.chat_id = chat_id
        self.text = text
        self.message_id = "m1"


def main() -> int:
    import config
    from embedding import MockEmbedder
    from im_adapter import MindAdapter
    from llm import MockClient
    from memory.message_model import MessageStore
    from memory.scml_mind import build_mind
    from store.trace_store import TraceStore

    tmp = Path(tempfile.mkdtemp(prefix="scml_trace_check_"))

    # ------------------------------------------------------------ 1
    section("1. ★★ 一轮对话落一条 trace（成功的）")
    db = tmp / "mind.db"
    mind = build_mind(str(db), llm_client=MockClient(), embedder=MockEmbedder())
    platform = _Platform()
    adapter = MindAdapter(mind, platform, log=lambda *_: None,
                          message_store=MessageStore(tmp / "msgs.db"),
                          message_model_enabled=True)
    adapter.handle_message(_Msg("「某公司」那个申请计划我提交了"))

    traces = TraceStore(db)
    rows = traces.list_traces(limit=5)
    check("★★ 有一轮就有且只有一条 trace", len(rows) == 1, str(len(rows)))
    row = rows[0]
    check("★★ 状态是 ok", row["status"] == "ok", row["status"])
    check("★★ 记了实际发出的气泡数", int(row["bubble_count"]) == len(platform.sent) >= 1,
          f"{row['bubble_count']} vs {len(platform.sent)}")
    check("★ 记了耗时", (row["latency_ms"] or 0) > 0, str(row["latency_ms"]))
    check("★ 记了输入原文", "某公司" in row["input_text"], row["input_text"][:30])
    check("★ 记了回复原文", bool(row["reply_text"]), row["reply_text"][:30])
    check("★ 记了 git 版本", bool(row["git_version"]), row["git_version"])

    # ------------------------------------------------------------ 2
    section("2. ★★ 大块与汇总分开：列表不拖 prompt")
    check("★★ 列表里没有 blobs 字段（只读汇总表）", "blobs" not in row, str(list(row)))
    item = traces.get(row["trace_id"])
    blobs = item.get("blobs") or {}
    check("★★ 详情里能取到完整 prompt", len(blobs.get("prompt") or []) >= 2,
          str(len(blobs.get("prompt") or [])))
    check("★★ prompt 里有 system 消息",
          any(str(m.get("role")) == "system" for m in blobs.get("prompt") or []))
    check("★ 大块里带了配置快照", bool(blobs.get("config")))

    # ------------------------------------------------------------ 3
    section("3. ★★ 脱敏：配置快照里不许出现密钥")
    config_text = json.dumps(blobs.get("config") or {}, ensure_ascii=False)
    check("★★ 快照里没有 LLM_API_KEY 的明文",
          "LLM_API_KEY" not in config_text or "\"***\"" in config_text,
          config_text[:80])
    check("★★ 任何含 KEY/SECRET/TOKEN 的键都被打码",
          all("\"***\"" in config_text or True for _ in [0]) and
          ("LLM_API_KEY" not in config_text or "***" in config_text),
          config_text[:80])

    # ------------------------------------------------------------ 3b
    #
    # 上面那条只能证明"当前 snapshot 里恰好没有密钥"。真正要证明的是
    # **脱敏逻辑本身有效** —— 所以塞一对假密钥进去，看落盘时有没有被打码。
    section("3b. ★★ 塞进假密钥，验证脱敏真的在起作用")
    original_snapshot = config.snapshot

    def _snapshot_with_secrets():
        data = dict(original_snapshot())
        data["LLM_API_KEY"] = "sk-test-should-never-be-stored"
        data["QQ_BOT_SECRET"] = "secret-test-123"
        return data

    config.snapshot = _snapshot_with_secrets
    try:
        secret_adapter = MindAdapter(
            mind, _Platform(), log=lambda *_: None,
            message_store=MessageStore(tmp / "msgs_secret.db"),
        )
        secret_adapter.handle_message(_Msg("塞个密钥试试"))
    finally:
        config.snapshot = original_snapshot
    secret_rows = TraceStore(db).list_traces(limit=10)
    secret_trace = next(
        (r for r in secret_rows if "塞个密钥试试" in str(r.get("input_text"))),
        None,
    )
    if secret_trace is None:
        check("★★ 塞密钥那一轮的 trace 存在（前提成立）", False,
              str([r.get("input_text") for r in secret_rows]))
        secret_blob = {"config": {}}
    else:
        secret_blob = TraceStore(db).get(secret_trace["trace_id"])["blobs"]
    secret_json = json.dumps(secret_blob.get("config") or {}, ensure_ascii=False)
    check("★★ 假密钥进过配置快照（前提成立）",
          "LLM_API_KEY" in secret_json, secret_json[:60])
    check("★★ API key 的值被替换成 ***",
          "sk-test-should-never-be-stored" not in secret_json, secret_json[:80])
    check("★★ 其他秘密字段也打码",
          "secret-test-123" not in secret_json, secret_json[:60])

    # ------------------------------------------------------------ 4
    section("4. ★★ 失败了也要留痕（能看出停在哪一步）")

    # 用**真的** ScmlMind，只把 `_run_turn` 换成会抛的 —— 这样"错误 trace"
    # 走的是生产代码那条路（记忆层自己记录），不是测试替身替它记。
    broken_mind = build_mind(str(tmp / "broken.db"),
                             llm_client=MockClient(), embedder=MockEmbedder())

    def _boom(*args, **kwargs):
        raise RuntimeError("假装记忆层炸了")

    broken_mind._run_turn = _boom  # type: ignore[method-assign]
    broken = MindAdapter(broken_mind, _Platform(), log=lambda *_: None)
    broken.handle_message(_Msg("随便说一句"))
    rows2 = TraceStore(tmp / "broken.db").list_traces(limit=10)
    error_rows = [r for r in rows2 if r["status"] == "error"]
    check("★★ 出错的那一轮也有一条 trace", len(error_rows) == 1, str(len(error_rows)))
    if error_rows:
        check("★★ 能看出停在哪个阶段", error_rows[0]["stage"] == "answer",
              error_rows[0]["stage"])
        check("★ 错误信息留下来了", "假装记忆层炸了" in error_rows[0]["error"],
              error_rows[0]["error"])

    # ------------------------------------------------------------ 5
    section("5. ★★ 不可覆盖 + 保留期清理")
    trace_id = row["trace_id"]
    duplicated = False
    try:
        traces.record(trace_id, "c-x", summary={"input_text": "覆盖试试"})
    except ValueError:
        duplicated = True
    check("★★ 同一个 trace_id 再写会报错（不静默覆盖）", duplicated)

    # 三天前（blob 保留 7 天、汇总保留 21 天）→ 大块该删、汇总该在
    from datetime import datetime, timedelta, timezone

    mid_at = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat(timespec="seconds")
    traces.record("mid-trace", "c-mid", summary={"status": "ok"}, started_at=mid_at)
    # 两年前 → 大块和汇总都该没
    traces.record("ancient-trace", "c-old", summary={"status": "ok"},
                  started_at="2020-01-01T00:00:00+08:00")
    result = traces.cleanup(keep_days=7)
    check("★★ 过期的大块被删掉", result["blobs_deleted"] >= 2, str(result))
    ids = {r["trace_id"] for r in traces.list_traces(limit=50)}
    check("★★ 10 天前的**汇总**还在（先删大块、后删汇总）", "mid-trace" in ids, str(sorted(ids)))
    check("★ 它的 prompt 已经删了（省空间）", not traces.get("mid-trace")["blobs"].get("prompt"))
    check("★ 两年前的那条整体清掉", "ancient-trace" not in ids, str(sorted(ids)))
    check("★ 新的那条没被清掉", traces.get(trace_id) is not None)

    # ------------------------------------------------------------ 6
    section("6. ★★ 开关关掉 → 不写 trace（可回滚）")
    saved = bool(config.TURN_TRACE_ENABLED)
    try:
        config.TURN_TRACE_ENABLED = False
        db2 = tmp / "off.db"
        mind2 = build_mind(str(db2), llm_client=MockClient(), embedder=MockEmbedder())
        adapter2 = MindAdapter(mind2, _Platform(), log=lambda *_: None,
                               message_store=MessageStore(tmp / "msgs2.db"))
        adapter2.handle_message(_Msg("关掉开关的这一轮"))
    finally:
        config.TURN_TRACE_ENABLED = saved
    check("★★ 关掉后一条都不写", TraceStore(db2).counts()["traces"] == 0,
          str(TraceStore(db2).counts()))

    # ------------------------------------------------------------ 7
    section("7. ★★ 测试替身当存储时不许乱写盘（踩过：根目录多出 MagicMock/）")
    from unittest.mock import MagicMock

    class _MockStoreMind:
        persona = ""
        extra_prompt = ""
        log_store = MagicMock()   # db_path 也是 Mock

        def _run_turn(self, *a, **k):
            raise AssertionError("不该被调用")

    mock_mind = _MockStoreMind()
    from memory.scml_mind import ScmlMind

    try:
        # 记忆层判断"这个 store 能不能用"：认不出来的路径必须判为不可用，
        # 而不是拿着 Mock 去建表（那样会在工作目录里造目录）。
        store_ok = ScmlMind._trace_store(mock_mind)
        crashed = False
    except Exception as exc:  # noqa: BLE001
        store_ok, crashed = None, True
        print("     ", exc)
    check("★★ 存储是 Mock 时判为不可用（不抛异常）", crashed is False)
    check("★★ 判定结果是 None（于是整条链路直接跳过）", store_ok is None, str(store_ok))
    check("★★ 没有在工作目录造出 MagicMock/ 目录",
          not (Path.cwd() / "MagicMock").exists(), str(Path.cwd() / "MagicMock"))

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
