"""统一写操作执行器的命令行（管理页面调它，人也调它）。

```text
python tools/ops.py handlers                          # 页面允许做哪些写操作
python tools/ops.py submit --type mute.add \
    --payload '{"chat_id":"c2c:ABC","reason":"辱骂","until":"2026-11-01T00:00:00"}' \
    --reason "用户投诉" --key "mute-abc-1" --json
python tools/ops.py submit --type mute.add --payload '{"chat_id":"c2c:ABC"}' --dry-run
python tools/ops.py list -n 30 [--status failed] [--type mute.add] --json
python tools/ops.py show <operation_id> --json
python tools/ops.py reconcile                        # 把上次崩了留下的 running 标成 interrupted
```

## 三条规矩（和 `service/ops.py` 一致）

1. **命令只能来自白名单**：`--type` 不在注册表里直接拒绝；
2. **重复点击不会执行两次**：带 `--key` 的幂等键，同键同内容返回原操作，同键不同内容报冲突；
3. **危险操作先 `--dry-run`**：只返回"会发生什么"，人确认后再提交一次真的。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from console_io import force_utf8_stdout  # noqa: E402


def _emit(payload, as_json: bool, human: str = "") -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(human or json.dumps(payload, ensure_ascii=False, indent=2))


def _runner():
    from service.ops import OpsRunner

    return OpsRunner(log=lambda message: print(message, file=sys.stderr))


def cmd_handlers(args) -> int:
    items = _runner().handlers_view()
    if args.json:
        _emit({"handlers": items}, True)
        return 0
    print(f"{'type':<18}{'危险':<6}{'长任务':<7}{'写锁范围':<10}说明")
    for item in items:
        print(f"{item['type']:<18}{('★' if item['danger'] else ''):<6}"
              f"{('★' if item['long'] else ''):<7}{item['lock_scope']:<10}"
              f"{item['label']}　{item['notes']}")
    return 0


def cmd_submit(args) -> int:
    raw = args.payload
    if args.payload_file:
        try:
            raw = Path(args.payload_file).read_text(encoding="utf-8")
        except OSError as exc:
            _emit({"ok": False, "error": f"读不到 --payload-file：{exc}"}, args.json,
                  f"[!] 读不到 --payload-file：{exc}")
            return 1
    try:
        payload = json.loads(raw) if raw else {}
    except json.JSONDecodeError as exc:
        _emit({"ok": False, "error": f"--payload 不是合法 JSON：{exc}"}, args.json,
              f"[!] --payload 不是合法 JSON：{exc}")
        return 1
    if not isinstance(payload, dict):
        _emit({"ok": False, "error": "--payload 必须是对象"}, args.json,
              "[!] --payload 必须是 {\"key\": value} 形式")
        return 1
    try:
        op = _runner().submit(
            args.type, payload, target=args.target, reason=args.reason,
            requested_by=args.by, idempotency_key=args.key, dry_run=args.dry_run,
            confirm_of=args.confirm_of, preview_hash=args.preview_hash,
        )
    except ValueError as exc:
        _emit({"ok": False, "error": str(exc)}, args.json, f"[!] {exc}")
        return 1
    ok = op.get("status") in {"succeeded", "waiting_confirmation"}
    human = (
        f"[{'OK' if ok else '!'}] {op.get('op_type')} → {op.get('status')}"
        f"  操作号 {op.get('operation_id')}"
        + (f"\n     错误：{op.get('error')}" if op.get("error") else "")
        + (f"\n     结果：{json.dumps(json.loads(op['result_json']), ensure_ascii=False)[:300]}"
           if op.get("result_json") else "")
        + (f"\n     preview_hash：{op['preview_hash']}（{op.get('expires_at')} 前有效）"
           if op.get("preview_hash") else "")
        + ("\n     （这是 dry-run 预览，没真的执行；确认请用 --confirm-of + --preview-hash）"
           if args.dry_run else "")
    )
    _emit({"ok": ok, "operation": op}, args.json, human)
    return 0 if ok else 2


def cmd_list(args) -> int:
    from store.ops_store import OpsStore
    from service.ops import ops_db_path

    rows = OpsStore(ops_db_path()).list_ops(
        status=args.status, op_type=args.type, limit=args.n
    )
    if args.json:
        _emit({"operations": rows}, True)
        return 0
    if not rows:
        print("还没有任何写操作记录。")
        return 0
    print(f"{'时间':<20}{'操作号':<18}{'类型':<16}{'状态':<14}目标")
    for row in rows:
        print(f"{str(row['created_at'])[:19]:<20}{row['operation_id']:<18}"
              f"{row['op_type']:<16}{row['status']:<14}{row['target'] or '—'}")
    return 0


def cmd_show(args) -> int:
    from store.ops_store import OpsStore
    from service.ops import ops_db_path

    op = OpsStore(ops_db_path()).get(args.operation_id)
    if not op:
        _emit({"ok": False, "error": "没有这个操作"}, args.json,
              f"[!] 没有这个操作：{args.operation_id}")
        return 1
    def _parse(text: str):
        try:
            return json.loads(text) if text else None
        except json.JSONDecodeError:
            return text

    view = dict(op)
    for key in ("payload_json", "before_json", "after_json", "result_json"):
        view[key.replace("_json", "")] = _parse(op.get(key) or "")
    human = (
        f"操作号  {op['operation_id']}（{op['op_type']}）\n"
        f"状态    {op['status']}   阶段 {op['stage'] or '—'}\n"
        f"人/原因 {op['requested_by']} / {op['reason'] or '—'}\n"
        f"目标    {op['target'] or '—'}\n"
        f"时间    {op['created_at']} → {op.get('finished_at') or '（未结束）'}"
        + (f"\n错误    {op['error']}" if op.get("error") else "")
        + f"\n参数    {json.dumps(view.get('payload'), ensure_ascii=False)}"
        + (f"\n结果    {json.dumps(view.get('result'), ensure_ascii=False)[:400]}"
           if view.get("result") else "")
    )
    _emit({"ok": True, "operation": view}, args.json, human)
    return 0


def cmd_reconcile(args) -> int:
    result = _runner().reconcile()
    _emit({"ok": True, **result}, args.json,
          f"[OK] 对账完成：把 {result['interrupted']} 条 running 标成 interrupted（不自动重放）")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="统一写操作执行器")
    parser.add_argument("--json", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    def _sub(name: str, **kwargs):
        child = sub.add_parser(name, **kwargs)
        child.add_argument("--json", action="store_true")
        return child

    _sub("handlers", help="列出允许的写操作")

    submit = _sub("submit", help="提交一个写操作")
    submit.add_argument("--type", required=True)
    submit.add_argument("--payload", default="{}",
                        help="JSON 对象（Windows 命令行引号很麻烦，能用就用 --payload-file）")
    submit.add_argument("--payload-file", default=None,
                        help="从文件读 JSON（推荐：避免 shell 吃掉引号）")
    submit.add_argument("--target", default="", help="目标对象（用户号/线 id 等）")
    submit.add_argument("--reason", default="")
    submit.add_argument("--by", default="user")
    submit.add_argument("--key", default=None, help="幂等键（防重复点击）")
    submit.add_argument("--dry-run", action="store_true", help="只预览，不执行")
    # ★ 2026-10-28：预检和执行必须绑定。确认时用下面两个参数，
    #   而不是"再提交一次同样的参数"（那样可能出现"看的是 A、执行的是 B"）。
    submit.add_argument("--confirm-of", default=None,
                        help="要确认的 dry-run 操作号（执行**那一条**）")
    submit.add_argument("--preview-hash", default=None,
                        help="dry-run 返回的 preview_hash，原样回传")

    list_p = _sub("list", help="操作台账")
    list_p.add_argument("-n", type=int, default=30)
    list_p.add_argument("--status", default=None)
    list_p.add_argument("--type", default=None)

    show = _sub("show", help="看一个操作的完整记录")
    show.add_argument("operation_id")

    _sub("reconcile", help="把上次崩了留下的 running 标成 interrupted")
    return parser


def main(argv: list[str] | None = None) -> int:
    force_utf8_stdout()
    args = build_parser().parse_args(argv)
    handlers = {
        "handlers": cmd_handlers, "submit": cmd_submit,
        "list": cmd_list, "show": cmd_show, "reconcile": cmd_reconcile,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
