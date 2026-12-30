"""启动管理 API（**只监听 127.0.0.1**，默认端口 8790）。

```bash
python -m api.server                    # 默认 http://127.0.0.1:8790
python -m api.server --port 8791 --reload
SCML_API_TOKEN=xxx python -m api.server # 需要 Bearer token 才能访问 /api/v1/*
```

## 为什么单独一个进程

业务服务（`run_service.py`）是"聊天机器人"，管理 API 是"看它、管它"的。
两者分开：

- 停掉业务服务**不会**把管理页面自己也停掉（否则页面一关就没法重启）；
- API 挂了不影响聊天；
- 写操作通过 `service.ops` 的执行器串行，不直接和业务服务抢库写。

## 不要绑 0.0.0.0

默认 `127.0.0.1`：本机才能访问。要局域网/手机访问，**必须**同时设
`SCML_API_TOKEN`，否则等于把"停服/改人格"这些按钮交给整个局域网。
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _token_file() -> Path:
    from store.paths import data_root

    return data_root() / "api_token.txt"


def _ensure_token(explicit: str | None) -> str:
    """拿到这次要用的 token（**默认永远有**）。

    顺序：命令行/环境变量 → 文件 `data/api_token.txt` → 新生成并写文件。
    为什么默认就有：管理 API 能停服、改人格、改画像 ——
    本机不设 token 等于"任何本机进程/网页都能改"，所以安全是默认值，
    "不要鉴权"必须显式说（`--insecure-no-auth`）。
    """
    if explicit:
        return explicit.strip()
    env_token = os.environ.get("SCML_API_TOKEN", "").strip()
    if env_token:
        return env_token
    path = _token_file()
    try:
        if path.is_file():
            saved = path.read_text(encoding="utf-8").strip()
            if saved:
                return saved
    except OSError:
        pass
    token = secrets.token_urlsafe(24)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(token, encoding="utf-8")
    except OSError:
        pass
    return token


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SCML 管理 API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--reload", action="store_true", help="改代码自动重载（开发用）")
    parser.add_argument("--allow-remote", action="store_true",
                        help="允许非本机地址监听（必须先设 SCML_API_TOKEN）")
    parser.add_argument("--token", default=None,
                        help="指定 token（默认自动生成并存到 data/api_token.txt）")
    parser.add_argument("--insecure-no-auth", action="store_true",
                        help="**不安全**：完全不鉴权（只允许本机监听时可用）")
    parser.add_argument("--no-browser", action="store_true",
                        help="不要自动打开浏览器")
    args = parser.parse_args(argv)

    token = "" if args.insecure_no_auth else _ensure_token(args.token)
    os.environ["SCML_API_TOKEN"] = token
    is_loopback = args.host in {"127.0.0.1", "localhost", "::1"}
    try:
        is_loopback = is_loopback or ipaddress.ip_address(args.host).is_loopback
    except ValueError:
        pass
    if not is_loopback and not args.allow_remote:
        print("[!] 拒绝监听非本机地址：加 --allow-remote 之前先把安全想清楚", file=sys.stderr)
        return 2
    if not is_loopback and not token:
        print("[!] 非本机监听必须设置 SCML_API_TOKEN（否则局域网谁都能停服/改人格）",
              file=sys.stderr)
        return 2
    if args.insecure_no_auth and not is_loopback:
        print("[!] --insecure-no-auth 只允许本机监听", file=sys.stderr)
        return 2

    if token:
        print()
        print("=" * 58)
        print(f"  管理 API : http://{args.host}:{args.port}/docs")
        print(f"  管理台   : http://{args.host}:{args.port}/")
        print(f"  Token    : {token}")
        print(f"  存在     : {_token_file()}")
        print("  页面请求时带：Authorization: Bearer <token>")
        print("=" * 58)
        print()
    else:
        print("[!] 已关闭鉴权（--insecure-no-auth）：本机任何进程都能改设置",
              file=sys.stderr)

    # 本机启动时自动打开管理台。前端（web/）已不在公开仓库：没有构建产物时不要打开 404。
    page_url = f"http://{'127.0.0.1' if args.host in ('0.0.0.0', '::') else args.host}:{args.port}/"
    web_available = (ROOT / "web" / "dist" / "index.html").is_file()
    if not args.no_browser and is_loopback and web_available:
        import threading
        import webbrowser

        def _open() -> None:
            try:
                webbrowser.open(page_url)
            except Exception:  # noqa: BLE001 —— 打不开浏览器不算错误
                pass

        threading.Timer(1.5, _open).start()
        print(f"  浏览器会自动打开：{page_url}（不想自动开就加 --no-browser）")
    else:
        if not web_available:
            print("  前端未随本仓库提供；请用 /docs 查看 API。")

    import uvicorn

    uvicorn.run(
        "api.app:app", host=args.host, port=args.port,
        reload=args.reload, log_level="info",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
