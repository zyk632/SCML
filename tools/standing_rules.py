"""常驻偏好（Standing Rules）管理工具。

用法：

    python tools/standing_rules.py list
    python tools/standing_rules.py add "聊天文本少用句号/逗号，尽量用空格断句；代码和必要标点不受影响。" --key style.punctuation
    python tools/standing_rules.py remove style.punctuation

默认操作 `data/users/default/store.db`；也可以用 `--db` 指定。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SCML 常驻偏好管理")
    parser.add_argument("--db", default=str(ROOT / "data" / "users" / "default" / "store.db"))
    sub = parser.add_subparsers(dest="cmd", required=True)

    add = sub.add_parser("add")
    add.add_argument("value")
    add.add_argument("--key", required=True)
    add.add_argument("--priority", type=int, default=80)
    add.add_argument("--source", default="")
    add.add_argument("--scope", choices=["user", "global", "thread"],
                     default="private")
    add.add_argument("--thread", default="", help="thread 级的 thread_id")

    list_parser = sub.add_parser("list")
    list_parser.add_argument("--thread", default="",
                             help="解析到这个线程的生效规则（含继承）")

    sub.add_parser("seed-base")

    remove = sub.add_parser("remove")
    remove.add_argument("key")
    remove.add_argument("--scope", choices=["user", "global", "thread"],
                        default="private")
    remove.add_argument("--thread", default="")

    args = parser.parse_args(argv)
    from store.log_store import LogStore

    store = LogStore(Path(args.db))
    if args.cmd == "seed-base":
        from memory.standing_rules import seed_base_rules

        seed_base_rules(store)
        print("[OK] 已种入跨会话基类行为规则")
        return 0
    owner_id = getattr(args, "thread", "") if getattr(args, "scope", "") == "thread" else ""
    if args.cmd == "add":
        if args.scope == "thread" and not args.thread:
            print("[!] --scope thread 必须同时给 --thread")
            return 2
        rule = store.put_standing_rule(
            args.key, args.value, scope=args.scope, owner_id=owner_id,
            source_refs=[args.source] if args.source else [],
            priority=args.priority,
        )
        print(f"[OK] 已写入常驻规则 {rule['key']} [{rule['scope']}]：{rule['value']}")
    elif args.cmd == "remove":
        changed = store.deactivate_standing_rule(
            args.key, scope=args.scope, owner_id=owner_id
        )
        print(f"[{'OK' if changed else '--'}] {args.key} "
              f"{'已停用' if changed else '没有 active 版本'}")
    else:
        rules = store.effective_standing_rules(getattr(args, "thread", ""))
        if not rules:
            print("（没有常驻规则）")
            return 0
        for rule in rules:
            print(f"{rule['key']}  [{rule['scope']}]  {rule['value']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
