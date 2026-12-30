"""用户登记表的命令行入口（给管理页面/自己用）。

```text
python tools/user_admin.py list
python tools/user_admin.py show U003
python tools/user_admin.py show "c2c:<openid>
python tools/user_admin.py alias U003 示例用户
python tools/user_admin.py persona U003 blue_fish     # 只对这个用户生效
python tools/user_admin.py persona U003 ""            # 清空 → 回到全局默认
python tools/user_admin.py prompt U003 "这个号是测试号 回答尽量短"
python tools/user_admin.py prompt U003 ""
python tools/user_admin.py list --json
```

## 它管的是什么

- **序号**：第一次见到某个 chat 就分配 `U001/U002...`，以后对外就说"U003"；
- **按用户覆盖**：`persona`（人格）、`extra_prompt`（本人补充要求）。

记忆 / 话题线 / 常驻规则**不在这里**：它们本来就在各用户的租户库里，
天然按用户隔离，用 `memctl.py` / `tools/standing_rules.py` 管。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from console_io import force_utf8_stdout  # noqa: E402
from store.user_registry import UserRegistry  # noqa: E402


def _emit(payload, as_json: bool, human: str = "") -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(human or json.dumps(payload, ensure_ascii=False, indent=2))


def cmd_list(args) -> int:
    reg = UserRegistry(args.db)
    rows = reg.list_users()
    if args.json:
        _emit({"users": rows}, True)
        return 0
    if not rows:
        print("还没有登记任何用户（服务第一次收到消息时会自动登记）。")
        return 0
    print(f"{'序号':<6}{'备注':<10}{'人格':<12}{'补充要求':<10}chat_id")
    for row in rows:
        print(f"U{int(row['user_no']):03d}  {row['alias'][:8]:<10}"
              f"{(row['persona'] or '(默认)')[:10]:<12}"
              f"{('有' if row['extra_prompt'] else '—'):<10}{row['chat_id']}")
    return 0


def cmd_show(args) -> int:
    reg = UserRegistry(args.db)
    row = reg.find(args.key)
    if not row:
        _emit({"ok": False, "error": "没找到这个用户"}, args.json,
              f"[!] 没找到：{args.key}")
        return 1
    human = (
        f"U{int(row['user_no']):03d}\n"
        f"  chat_id     {row['chat_id']}\n"
        f"  备注        {row['alias'] or '（没写）'}\n"
        f"  人格        {row['persona'] or '（用全局默认）'}\n"
        f"  补充要求    {row['extra_prompt'] or '（没写）'}\n"
        f"  登记时间    {row['created_at']}"
    )
    _emit({"ok": True, "user": row}, args.json, human)
    return 0


def _update(args, field: str, label: str) -> int:
    reg = UserRegistry(args.db)
    row = reg.find(args.key)
    if not row:
        _emit({"ok": False, "error": "没找到这个用户"}, args.json,
              f"[!] 没找到：{args.key}（先让服务收到他一条消息，或 list 看看）")
        return 1
    if field == "persona" and args.value:
        # 提前校验人格文件存在，避免"改了但下一轮加载失败退回默认"
        from personas import list_personas

        if args.value not in list_personas():
            _emit({"ok": False, "error": f"没有人格 {args.value}"}, args.json,
                  f"[!] 没有人格「{args.value}」，可选：{list_personas()}")
            return 1
    updated = reg.update(str(row["chat_id"]), **{field: args.value})
    _emit({"ok": True, "user": updated}, args.json,
          f"[OK] U{int(updated['user_no']):03d} 的{label} = "
          f"{args.value or '（清空，回到默认）'}")
    return 0


def cmd_alias(args) -> int:
    return _update(args, "alias", "备注")


def cmd_persona(args) -> int:
    return _update(args, "persona", "人格")


def cmd_prompt(args) -> int:
    return _update(args, "extra_prompt", "补充要求")


def cmd_ensure(args) -> int:
    reg = UserRegistry(args.db)
    row = reg.ensure(args.chat_id, alias=args.alias)
    _emit({"ok": True, "user": row}, args.json,
          f"[OK] U{int(row['user_no']):03d} ↔ {row['chat_id']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="用户登记 / 按用户覆盖设置")
    parser.add_argument("--db", default=None, help="登记库路径（默认 data/admin.db）")
    parser.add_argument("--json", action="store_true", help="输出 JSON（给页面用）")
    sub = parser.add_subparsers(dest="command", required=True)

    def _sub(name: str, **kwargs):
        child = sub.add_parser(name, **kwargs)
        child.add_argument("--json", action="store_true", help="输出 JSON")
        return child

    _sub("list", help="列出所有用户")

    show = _sub("show", help="看一个用户")
    show.add_argument("key", help="U003 或完整 chat_id")

    ensure = _sub("ensure", help="手动登记一个 chat")
    ensure.add_argument("chat_id")
    ensure.add_argument("--alias", default="")

    for name, help_text in (
        ("alias", "改备注名"),
        ("persona", "改这个用户的人格（空字符串=回到全局默认）"),
        ("prompt", "改这个用户的补充要求（空字符串=清空）"),
    ):
        child = _sub(name, help=help_text)
        child.add_argument("key", help="U003 或完整 chat_id")
        child.add_argument("value")
    return parser


def main(argv: list[str] | None = None) -> int:
    force_utf8_stdout()
    args = build_parser().parse_args(argv)
    handlers = {
        "list": cmd_list, "show": cmd_show, "ensure": cmd_ensure,
        "alias": cmd_alias, "persona": cmd_persona, "prompt": cmd_prompt,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
