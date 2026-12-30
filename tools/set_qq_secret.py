"""把 QQ_BOT_APPID / QQ_BOT_SECRET 写进 `.env`（**secret 不回显、不进聊天记录**）。

用法：

    python tools/set_qq_secret.py                  # 只设置 secret（隐藏输入）
    python tools/set_qq_secret.py --appid 123456   # 同时更新 AppID
    python tools/set_qq_secret.py --appid 123456 --appid-only   # 只改 AppID

也可以双击 `设置QQ密钥.bat`。

## 为什么单独一个脚本

AppSecret 是密钥。**不要把它发在聊天窗口里**（聊天记录会留底），
也不要让它出现在命令行参数里（进程列表可见）。这里用 `getpass` 隐藏输入，
只写进 `.env`（已在 `.gitignore`），终端只打印"长度"，不打印内容。
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT / ".env"


def _replace_or_append(lines: list[str], key: str, value: str) -> list[str]:
    """替换 `KEY=...` 那一行；没有就在末尾补一行。保留其它内容与注释。"""
    prefix = f"{key}="
    replaced = False
    out: list[str] = []
    for line in lines:
        if line.strip().startswith(prefix):
            out.append(f"{key}={value}")
            replaced = True
        else:
            out.append(line)
    if not replaced:
        if out and not out[-1].endswith("\n"):
            out[-1] = out[-1] + "\n"
        out.append(f"{key}={value}\n")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="设置 QQ 官方机器人凭证（写入 .env）")
    parser.add_argument("--appid", default=None, help="QQ_BOT_APPID（公开，可出现在命令行）")
    parser.add_argument("--appid-only", action="store_true", help="只写 AppID，不提示 secret")
    args = parser.parse_args(argv)

    if not ENV_PATH.is_file():
        print(f"[x] 找不到 {ENV_PATH}。先把 .env.example 复制成 .env。")
        return 2

    lines = ENV_PATH.read_text(encoding="utf-8").splitlines(keepends=True)

    if args.appid:
        app_id = "".join(ch for ch in args.appid if ch.isdigit())
        if not app_id:
            print("[x] AppID 应该是纯数字。")
            return 2
        lines = _replace_or_append(lines, "QQ_BOT_APPID", app_id)
        ENV_PATH.write_text("".join(lines), encoding="utf-8")
        print(f"[OK] QQ_BOT_APPID={app_id} 已写入 .env")

    if args.appid_only:
        return 0

    print()
    print("请粘贴 AppSecret（输入时**不会显示**，粘贴后回车）：")
    try:
        secret = getpass.getpass("QQ_BOT_SECRET: ").strip()
    except (EOFError, KeyboardInterrupt):
        print("\n[i] 已取消，没有修改。")
        return 1

    if not secret:
        print("[i] 空输入，没有修改。")
        return 1
    if any(ch.isspace() for ch in secret):
        print("[!] secret 里出现空白字符，可能粘贴多了。已拒绝写入。")
        return 2

    lines = ENV_PATH.read_text(encoding="utf-8").splitlines(keepends=True)
    lines = _replace_or_append(lines, "QQ_BOT_SECRET", secret)
    ENV_PATH.write_text("".join(lines), encoding="utf-8")

    # 只报长度：够确认"粘进去了"，又不泄露任何密钥内容。
    print(f"[OK] QQ_BOT_SECRET 已写入 .env（不回显，长度 {len(secret)}）")
    print("     这个窗口可以关掉了。接下来运行 `启动QQ.bat`。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
