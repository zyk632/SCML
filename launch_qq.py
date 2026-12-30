"""⚠️ 兼容入口：旧脚本名保留，实际服务入口是 `run_service.py`。

为什么还留着这个名字：`启动QQ.bat` 和用户习惯里都叫它 `launch_qq.py`，
直接删掉会让旧快捷方式失效。真正的实现已经搬到打包层（`service/` + `run_service.py`）：

- **并发**：按会话串行、跨会话并发（`service/dispatch.py`）
- **停机更新**：收尾 → 换代码 → 重启（`run_service.py` 的 `reload`）
- **观测**：`data/service/status.json` + 日志落盘

旧的 OneBot 参数（`--http-url` / `--ws-url` / `--token`）**已不适用**：
官方 API v2 只需要 AppID / AppSecret（在 `.env` 里）。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from console_io import force_utf8_stdout  # noqa: E402
from run_service import main  # noqa: E402

force_utf8_stdout()


if __name__ == "__main__":
    sys.exit(main())
