"""单个会话的"停服"/封禁（命令行）。

```text
python tools/mute_chat.py list
python tools/mute_chat.py add "c2c:ABC123" --reason "辱骂" --days 7
python tools/mute_chat.py add "c2c:ABC123" --reason "辱骂"      # 永久
python tools/mute_chat.py remove "c2c:ABC123"
python tools/mute_chat.py list --json      # 给管理页面用
```

## 和整体 stop 的区别

- `service_ctl.py stop` → **所有人都停**；
- 这里 → **只停这一个 chat**：他发什么都被丢弃（连"我在听"都不回），别人照常。

数据落在 `data/service_mute.json`（全局运维状态，不跟着租户库走）。
到期自动失效，不需要定时任务。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from console_io import force_utf8_stdout  # noqa: E402
from service import mute as mute_mod  # noqa: E402


def _emit(payload: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    for chat, entry in (payload.get("muted") or {}).items():
        until = entry.get("until") or "永久"
        print(f"  {chat}  直到 {until}  理由={entry.get('reason') or '（没写）'}")
    if not payload.get("muted"):
        print("  （当前没有停服的会话）")


def cmd_list(args) -> int:
    muted = mute_mod.list_muted()
    if args.json:
        print(json.dumps({"muted": muted}, ensure_ascii=False, indent=2))
        return 0
    print(f"停服中的会话（{len(muted)} 个）：")
    _emit({"muted": muted}, False)
    return 0


def cmd_add(args) -> int:
    until = None
    if args.days:
        until = (datetime.now() + timedelta(days=float(args.days))).isoformat(
            timespec="seconds"
        )
    entry = mute_mod.mute(args.chat_id, reason=args.reason, until=until)
    if args.json:
        print(json.dumps({"chat_id": args.chat_id, "entry": entry},
                         ensure_ascii=False, indent=2))
    else:
        print(f"[OK] 已停服：{args.chat_id}")
        print(f"     到 {entry.get('until') or '永久'}；理由：{entry.get('reason') or '（没写）'}")
        print("     他再发消息会被直接丢弃（连“我在听”都不回）；别人不受影响。")
    return 0


def cmd_remove(args) -> int:
    existed = mute_mod.unmute(args.chat_id)
    if args.json:
        print(json.dumps({"chat_id": args.chat_id, "removed": existed},
                         ensure_ascii=False, indent=2))
    else:
        print(f"[{'OK' if existed else 'i'}] {'已恢复：' if existed else '本来就没停：'}"
              f"{args.chat_id}")
    return 0 if existed else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="单会话停服（封禁）")
    parser.add_argument("--json", action="store_true", help="输出 JSON（给页面用）")
    sub = parser.add_subparsers(dest="command", required=True)

    # ⚠️ `--json` 在顶层和子命令上都要有：`list --json` 才不会被 argparse 拒掉。
    def _sub(name: str, **kwargs):
        child = sub.add_parser(name, **kwargs)
        child.add_argument("--json", action="store_true", help="输出 JSON（给页面用）")
        return child

    _sub("list", help="看谁被停了")

    add = _sub("add", help="停掉一个会话")
    add.add_argument("chat_id")
    add.add_argument("--reason", default="")
    add.add_argument("--days", type=float, default=0,
                     help="停几天；不填 = 永久")

    remove = _sub("remove", help="恢复一个会话")
    remove.add_argument("chat_id")
    return parser


def main(argv: list[str] | None = None) -> int:
    force_utf8_stdout()
    args = build_parser().parse_args(argv)
    handlers = {"list": cmd_list, "add": cmd_add, "remove": cmd_remove}
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
