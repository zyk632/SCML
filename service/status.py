"""服务日志与服务状态文件。

## 为什么日志要自己写文件

测试人员是**异步**反馈的（"昨天晚上它回了句怪话"），而控制台输出**滚掉了就没了**。
所以服务把 stdout/stderr **同时**写到控制台和 `data/service/logs/YYYY-MM-DD.log`，
出问题时按时间点查。

## 状态文件给谁看

`tools/service_ctl.py status`、以及停机更新前确认"现在有多少会话在跑"。
它是**覆盖写**（原子替换），不是追加 —— 它表示"此刻的状态"，不是历史。
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

# 同一进程里多个线程（状态心跳 / 控制循环）会同时写；Windows 上
# 两个 `os.replace` 撞同一个目标会 PermissionError。进程内先串行化。
_WRITE_LOCK = threading.Lock()


class Tee:
    """把写往控制台的内容同时写进文件。**线程安全**（多个会话会同时打印）。"""

    def __init__(self, stream: Any, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._stream = stream
        self._path = path
        self._file = path.open("a", encoding="utf-8", buffering=1)
        self._lock = threading.Lock()

    def write(self, data: str) -> int:
        if not isinstance(data, str):
            data = str(data)
        with self._lock:
            try:
                self._stream.write(data)
                self._stream.flush()
            except Exception:  # noqa: BLE001  控制台没了也不能影响服务
                pass
            try:
                self._file.write(data)
                self._file.flush()
            except Exception:  # noqa: BLE001
                pass
        return len(data)

    def flush(self) -> None:
        with self._lock:
            for target in (self._stream, self._file):
                try:
                    target.flush()
                except Exception:  # noqa: BLE001
                    pass

    def close(self) -> None:
        try:
            self._file.close()
        except Exception:  # noqa: BLE001
            pass

    def isatty(self) -> bool:
        return False

    @property
    def encoding(self) -> str:
        return "utf-8"


def install_file_log(log_dir: Path) -> Path:
    """把 stdout/stderr 改成 Tee，返回日志文件路径。调用一次即可。"""
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / f"{datetime.now().strftime('%Y-%m-%d')}.log"
    tee = Tee(sys.stdout, path)
    sys.stdout = tee  # type: ignore[assignment]
    sys.stderr = tee  # type: ignore[assignment]
    return path


class StatusFile:
    """`data/service/status.json` 的读写（覆盖写 + 原子替换）。"""

    def __init__(self, path: Path) -> None:
        self.path = path

    def write(self, **fields: Any) -> bool:
        """写一次状态。**绝不因为状态写失败而抛异常**（它只是观测，不是主流程）。

        2026-10-20 真机事故：两个实例同时写同一个 `status.json.tmp`，
        其中一个 `PermissionError` 直接退出 —— **观测设施把服务搞死了**。
        所以这里：① 临时文件名带 pid+时间戳，不共用；② 进程内串行化；
        ③ 失败重试一次；④ 再失败就返回 False，不抛。
        """
        with _WRITE_LOCK:
            return self._write_unlocked(fields)

    def _write_unlocked(self, fields: dict[str, Any]) -> bool:
        payload = {
            "pid": os.getpid(),
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            **fields,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(
            f".{self.path.name}.{os.getpid()}.{time.time_ns()}.tmp"
        )
        try:
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            for attempt in range(2):
                try:
                    os.replace(tmp, self.path)
                    return True
                except PermissionError:
                    if attempt == 0:
                        time.sleep(0.05)
            return False
        except OSError:
            return False
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    def read(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}


def git_commit(root: Path) -> str:
    """读 `.git` 拿当前提交号（**不调 git 子进程**：避免管道/编码的坑）。"""
    git_dir = root / ".git"
    head_file = git_dir / "HEAD"
    if not head_file.is_file():
        return "unknown"
    try:
        head = head_file.read_text(encoding="utf-8").strip()
    except OSError:
        return "unknown"
    if not head.startswith("ref:"):
        return head[:12]

    ref = head.split(":", 1)[1].strip()
    ref_file = git_dir / ref
    if ref_file.is_file():
        return ref_file.read_text(encoding="utf-8").strip()[:12]

    packed = git_dir / "packed-refs"
    if packed.is_file():
        for line in packed.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or line.startswith("^"):
                continue
            parts = line.split()
            if len(parts) == 2 and parts[1] == ref:
                return parts[0][:12]
    return "unknown"
