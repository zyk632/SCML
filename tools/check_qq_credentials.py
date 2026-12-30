"""验证 QQ 官方机器人凭证能不能用（**不打印 token / secret**）。

用法：

    python tools/check_qq_credentials.py

它会做三件事：

1. 用 `.env` 里的 `QQ_BOT_APPID` / `QQ_BOT_SECRET` 换 `access_token`；
2. 调 `GET /gateway` 拿 WebSocket 网关地址；
3. 打印结果（成功/失败码），**不打印任何密钥**。

> 这个脚本不发消息、不连 WS，所以可以反复跑，不会打扰测试人员。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()


def main() -> int:
    import config
    from platforms.qqbot import AccessToken, QQBotPlatform, QQBotError

    app_id = config.QQ_BOT_APPID.strip()
    secret = config.QQ_BOT_SECRET.strip()
    print(f"AppID : {app_id or '（空）'}")
    print(f"Secret: {'已配置（长度 %d）' % len(secret) if secret else '（空）'}")
    if not app_id or not secret:
        print()
        print("[x] 缺凭证。先运行 `设置QQ密钥.bat`（AppID 已经在 .env 里）。")
        return 2

    import httpx

    http = httpx.Client(timeout=config.QQ_BOT_HTTP_TIMEOUT_S)
    token = AccessToken(
        app_id, secret, base_url=config.QQ_BOT_BASE_URL, http=http,
        timeout=config.QQ_BOT_HTTP_TIMEOUT_S, log=lambda *_: None,
    )
    try:
        access = token.get()
    except QQBotError as exc:
        print()
        print(f"[x] 换 access_token 失败：{exc}")
        print("    常见原因：AppID/Secret 不匹配、机器人被封、主体未认证。")
        return 1
    print(f"[OK] access_token 获取成功（长度 {len(access)}，不显示内容）")

    platform = QQBotPlatform(
        app_id=app_id, client_secret=secret, base_url=config.QQ_BOT_BASE_URL,
        intents=config.QQ_BOT_INTENTS, http=http, log=lambda *_: None,
    )
    try:
        gateway = platform._api_request("GET", "/gateway")
    except Exception as exc:  # noqa: BLE001
        print(f"[x] 取网关失败：{type(exc).__name__}: {exc}")
        return 1
    url = str(gateway.get("url") or "").strip()
    print(f"[OK] 网关地址：{url or '（接口没返回 url）'}")

    print()
    print("凭证没问题。下一步：双击 `启动QQ.bat`（或 python run_service.py --user default）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
