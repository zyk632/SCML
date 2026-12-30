"""管理台的日志读取（2026-10-28）。

## 需求

用户原话：

> 控制台有没有输出日志 并且的话是不是分开输出的 点击一下可以查看具体状况

所以这里要解决三件事：

1. **有日志**：管理 API 自己也写一份 `data/api.log`（谁调了什么、多慢、什么状态码）；
2. **分开输出**：三个来源各自独立，页面可以切着看 ——
   - `service`：机器人本体的日志（`data/users/<tenant>/service/logs/<date>.log`）
   - `console`：`service_ctl start` 起的那个进程的控制台输出（`data/service/logs/console-*.log`）
   - `api`：管理 API 自己的请求日志（`data/api.log`）
3. **点一下看细节**：每行带 `line_no`，页面按行号取"前后 N 行"上下文。

## 为什么不读 stdout

进程的 stdout 已经被管理器/控制台接管了；再 hook 一遍容易互相抢。
**落文件**才是可靠的：日志文件本来就在，读它不影响任何人。
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any

import config

_MAX_READ_BYTES = 2_000_000     # 单个文件最多读 2MB（从尾部读，避免大文件卡住）
_MAX_API_LOG_BYTES = 4_000_000  # api.log 超过就截断重写

_TIME_RE = re.compile(r"^\[?(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})")


def data_root() -> Path:
    from store.paths import data_root as _root

    return _root()


def api_log_path() -> Path:
    return data_root() / "api.log"


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def append_api_log(text: str) -> None:
    """给管理 API 自己写一行日志。失败就算了（日志不能反过来搞挂服务）。"""
    try:
        path = api_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file() and path.stat().st_size > _MAX_API_LOG_BYTES:
            # 简单截断：保留最后 1/4，避免无限增长
            keep = path.read_bytes()[-_MAX_API_LOG_BYTES // 4:]
            path.write_bytes(keep)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(text.rstrip("\n") + "\n")
    except OSError:
        return


def tenant_log_dir(tenant: str = "default") -> Path:
    return data_root() / "users" / str(tenant or "default") / "service" / "logs"


def console_log_dir() -> Path:
    return data_root() / "service" / "logs"


def _latest(directory: Path, pattern: str = "*.log") -> Path | None:
    try:
        files = sorted(
            (path for path in directory.glob(pattern) if path.is_file()),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return None
    return files[0] if files else None


def resolve_source(source: str, tenant: str = "default") -> tuple[str, Path | None]:
    """来源 → (说明, 文件)。文件不存在返回 None（页面显示"还没产生日志"）。"""
    name = str(source or "service").strip().lower()
    if name == "api":
        return name, api_log_path() if api_log_path().is_file() else None
    if name == "console":
        return name, _latest(console_log_dir(), "console-*.log")
    if name == "service":
        return name, _latest(tenant_log_dir(tenant))
    raise ValueError(f"没有这个日志来源：{source}（可选 service / console / api）")


def sources_view(tenant: str = "default") -> list[dict[str, Any]]:
    """页面顶部的来源列表（带"有没有内容"）。"""
    labels = {
        "service": "机器人本体",
        "console": "启动控制台",
        "api": "管理 API",
    }
    notes = {
        "service": "聊天、记忆、话题线、巩固的日志（按天一个文件）",
        "console": "service_ctl start 起的那个进程的输出",
        "api": "页面调用 API 的请求日志（方法/路径/状态/耗时）",
    }
    out = []
    for name in ("service", "console", "api"):
        _, path = resolve_source(name, tenant)
        out.append({
            "source": name,
            "label": labels[name],
            "note": notes[name],
            "available": path is not None,
            "file": str(path) if path else "",
            "size": path.stat().st_size if path else 0,
        })
    return out


def parse_level(text: str) -> str:
    """按项目里的日志前缀判断级别（`[!]` 错误、`[i]` 信息）。"""
    line = str(text or "")
    if re.search(r"\[!\]|\bERROR\b|\bTraceback\b|\bException\b", line):
        return "error"
    if re.search(r"\[!?warn|\bWARN\b", line, re.IGNORECASE):
        return "warn"
    if re.search(r"\[i\]", line):
        return "info"
    return "info"


def _read_tail_lines(path: Path, limit: int) -> list[str]:
    """从文件尾部读最多 `limit` 行（不把整个大文件读进内存）。"""
    try:
        size = path.stat().st_size
    except OSError:
        return []
    read_bytes = min(size, _MAX_READ_BYTES)
    try:
        with path.open("rb") as handle:
            if size > read_bytes:
                handle.seek(size - read_bytes)
                handle.readline()  # 丢掉可能被截断的半行
            raw = handle.read()
    except OSError:
        return []
    text = raw.decode("utf-8", "replace")
    lines = text.splitlines()
    return lines[-max(1, int(limit)):]


def tail(source: str, *, tenant: str = "default", limit: int = 200,
         q: str = "") -> dict[str, Any]:
    """读某个来源的最后 N 行（可选关键词过滤）。返回给页面直接渲染。"""
    name, path = resolve_source(source, tenant)
    if path is None:
        return {
            "source": name, "file": "", "total": 0, "items": [],
            "available": False,
        }
    lines = _read_tail_lines(path, limit * 3 if q else limit)
    keyword = str(q or "").strip()
    if keyword:
        lines = [line for line in lines if keyword in line]
    lines = lines[-max(1, int(limit)):]
    total = len(lines)
    items = [
        {
            "line_no": total - index,
            "time": (match.group(1) if (match := _TIME_RE.match(line)) else ""),
            "level": parse_level(line),
            "text": line,
        }
        for index, line in enumerate(lines)
    ]
    items.reverse()  # 最新的在最上面
    return {
        "source": name, "file": str(path),
        "total": total, "items": items, "available": True,
    }


def context(source: str, *, line_no: int, tenant: str = "default",
            radius: int = 20) -> dict[str, Any]:
    """取某一行前后 `radius` 行（页面点一行看细节用）。"""
    name, path = resolve_source(source, tenant)
    if path is None:
        return {"source": name, "items": [], "available": False}
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            lines = handle.read().splitlines()
    except OSError:
        return {"source": name, "items": [], "available": False}
    total = len(lines)
    target = max(1, int(line_no))
    start = max(1, target - int(radius))
    end = min(total, target + int(radius))
    items = [
        {
            "line_no": number,
            "level": parse_level(lines[number - 1]),
            "text": lines[number - 1],
            "focus": number == target,
        }
        for number in range(start, end + 1)
    ]
    return {"source": name, "file": str(path), "total": total, "items": items,
            "available": True}
