"""输出编码兜底：让每个脚本**直接 python 跑**都能正常显示中文。

⚠️ 为什么需要（真实踩坑）：
    中文 Windows 控制台默认编码是 **GBK**。只要输出里出现一个 GBK 编不出的字符
    （最常见的是解码失败产生的替换字符 U+FFFD `�`），
    脚本就会以 UnicodeEncodeError 崩掉 —— 而且是**在打印阶段崩**，
    看起来像是"程序坏了"，其实是编码问题。

    更麻烦的是它**挑入口**：用 `run.bat`（先设了 PYTHONIOENCODING=utf-8）跑没事，
    直接 `python check-code.py` 跑就崩。这种"换个入口就挂"的问题最难查。

所以：不依赖调用方设环境变量，每个入口脚本在自己的进程里重设一次编码。
用 `errors="replace"` 兜底 —— 宁可显示成问号，也不要崩。
"""

from __future__ import annotations

import os
import sys


def force_utf8_stdout(encoding: str | None = None) -> bool:
    """把 stdout/stderr 强制成 UTF-8（或 `SCML_CONSOLE_ENCODING` 指定的编码）。

    返回是否至少成功重设了一个。

    ## 为什么会允许换编码（2026-10-19）

    默认 UTF-8 + `chcp 65001` 在 Windows Terminal / 新版 conhost 上正常。
    但有些老控制台字体不认 UTF-8 中文，会显示成方块/乱码。
    所以留一个退路：启动脚本里设 `SCML_CONSOLE_ENCODING=gbk` + `chcp 936`，
    Python 就按 GBK 输出（日志文件仍然是 UTF-8）。

    幂等：重复调用无副作用。拿不到 reconfigure（例如被重定向到非标准对象）时静默跳过。
    """
    target = (encoding or os.environ.get("SCML_CONSOLE_ENCODING") or "utf-8").strip()
    if target.lower() in {"utf8", "utf-8"}:
        target = "utf-8"
    elif target.lower() in {"gbk", "cp936", "936"}:
        target = "gbk"

    changed = False
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding=target, errors="replace")
            changed = True
        except (ValueError, OSError):
            # 流已经关闭或不支持重设 —— 不是致命问题，继续跑
            pass
    return changed
