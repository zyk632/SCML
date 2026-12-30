"""逐轮追踪的命令行（给管理页面/排查用）。

```text
python tools/trace_admin.py list                      # 最近 20 轮（只看汇总）
python tools/trace_admin.py list --chat "c2c:..." -n 50
python tools/trace_admin.py list --status error
python tools/trace_admin.py show <trace_id>            # 完整一轮（含 prompt/检索/配置）
python tools/trace_admin.py show <trace_id> --json
python tools/trace_admin.py cleanup                   # 按保留天数清理
python tools/trace_admin.py counts
```

## 为什么要有

管理页面的"诊断这条"按钮背后就是这个：**当时真正发给模型的 messages**、
当时的检索分解、当时的参数快照。不是事后按当前配置重算出来的东西。

## 注意

- `list` 只读汇总表（一屏几十行不会拖出几 MB 的 prompt）；
- `show` 才读大块；
- 所有输出都可以 `--json`，页面用这一份契约。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from console_io import force_utf8_stdout  # noqa: E402


def _store(db: str | None):
    from store.trace_store import TraceStore

    if db:
        path = Path(db)
    else:
        from store.paths import tenant_db

        path = tenant_db("default")
    return TraceStore(path)


def _emit(payload, as_json: bool, human: str) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2) if as_json else human)


def cmd_list(args) -> int:
    store = _store(args.db)
    rows = store.list_traces(chat_id=args.chat, status=args.status, limit=args.n)
    if args.json:
        _emit({"traces": rows}, True, "")
        return 0
    if not rows:
        print("（这段时间没有 trace；服务没在跑，或者 TURN_TRACE_ENABLED=0）")
        return 0
    print(f"{'时间':<20}{'id':<18}{'状态':<13}{'耗时':>8}  {'气泡':>3}  {'输入'}")
    for row in rows:
        elapsed = f"{row['latency_ms']/1000:.1f}s" if row["latency_ms"] else "-"
        print(f"{str(row['started_at'])[:19]:<20}{row['trace_id']:<18}"
              f"{row['status']:<13}{elapsed:>8}  {row['bubble_count']:>3}  "
              f"{str(row['input_text'])[:26]}")
    return 0


def cmd_show(args) -> int:
    store = _store(args.db)
    item = store.get(args.trace_id)
    if not item:
        _emit({"ok": False, "error": "没有这条 trace"}, args.json,
              f"[!] 没有这条 trace：{args.trace_id}")
        return 1
    if args.json:
        _emit({"ok": True, "trace": item}, True, "")
        return 0
    print(f"trace      {item['trace_id']}")
    print(f"时间       {item['started_at']} → {item.get('finished_at')}")
    print(f"chat       {item['chat_id']}   会话 {item['session_id']}   线 {item['thread_id']}")
    print(f"状态       {item['status']} {('（阶段：' + item['stage'] + '）') if item['stage'] else ''}")
    if item.get("error"):
        print(f"错误       {item['error']}")
    print(f"耗时       {item['latency_ms']} ms    LLM 调用 {item['llm_calls']} 次")
    print(f"token      prompt={item['prompt_tokens']} completion={item['completion_tokens']} "
          f"cache={item['cache_hit_tokens']}/{item['cache_miss_tokens']}")
    print(f"归线       {item['route_signal'] or '—'}（{item['route_why'] or '—'}）")
    print(f"记忆路由   {item['memory_route']}（{item['memory_route_reason']}）")
    print(f"人格       {item['persona'] or '（全局默认）'}")
    print(f"\n输入：{item['input_text']}")
    print(f"\n回复（{item['bubble_count']} 个气泡）：{item['reply_text']}")
    blobs = item.get("blobs") or {}
    bubbles = blobs.get("bubbles") or []
    if bubbles:
        print("  实际发出：")
        for index, bubble in enumerate(bubbles, 1):
            print(f"    {index}. {bubble}")
    retrieval = blobs.get("retrieval") or []
    if retrieval:
        print(f"\n检索命中 {len(retrieval)} 条：")
        for hit in retrieval[:8]:
            print(f"  - [{hit.get('layer', '?')}] {float(hit.get('score') or 0):.3f} "
                  f"{str(hit.get('content'))[:40]}")
    prompt = blobs.get("prompt") or []
    if prompt:
        print(f"\nprompt：{len(prompt)} 条消息，共 {sum(len(str(m.get('content'))) for m in prompt)} 字"
              "（--json 看全文）")
    return 0


def cmd_cleanup(args) -> int:
    import config

    store = _store(args.db)
    days = args.days if args.days is not None else int(config.TURN_TRACE_KEEP_DAYS)
    result = store.cleanup(keep_days=days)
    _emit({"ok": True, "keep_days": days, **result}, args.json,
          f"[OK] 清理完成（保留 {days} 天）：删大块 {result['blobs_deleted']}，"
          f"删汇总 {result['rows_deleted']}")
    return 0


def cmd_counts(args) -> int:
    store = _store(args.db)
    counts = store.counts()
    _emit({"ok": True, **counts}, args.json,
          f"trace {counts['traces']} 条，大块 {counts['blobs']} 条")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="逐轮追踪（诊断）")
    parser.add_argument("--db", default=None, help="库路径（默认默认用户的 store.db）")
    parser.add_argument("--json", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    def _sub(name: str, **kwargs):
        child = sub.add_parser(name, **kwargs)
        child.add_argument("--json", action="store_true")
        child.add_argument("--db", default=None)
        return child

    list_p = _sub("list", help="最近若干轮（汇总）")
    list_p.add_argument("--chat", default=None)
    list_p.add_argument("--status", default=None)
    list_p.add_argument("-n", type=int, default=20)

    show = _sub("show", help="看一轮的完整快照")
    show.add_argument("trace_id")

    clean = _sub("cleanup", help="按保留天数清理")
    clean.add_argument("--days", type=int, default=None)

    _sub("counts", help="看有多少条")
    return parser


def main(argv: list[str] | None = None) -> int:
    force_utf8_stdout()
    args = build_parser().parse_args(argv)
    handlers = {
        "list": cmd_list, "show": cmd_show,
        "cleanup": cmd_cleanup, "counts": cmd_counts,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
