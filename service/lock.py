"""单实例锁：**同一个机器人只允许一个服务进程**。

## 为什么必须要有（2026-10-20 真机事故）

用户开了两个窗口（一个是我们后台启的，一个是他自己双击的），两个进程同时：

- 抢 `status.json.tmp` → 一个 `PermissionError` 退出；
- 同时收 QQ 同一条消息 → 两边各回一次，`msg_id + msg_seq` 撞车
  （`40054005 消息被去重`）；
- 用户看到"消息太密/三个气泡/重复"。

所以启动时先拿一个**进程级文件锁**；拿不到就明确说"已有实例在跑"，不要起第二个。

## 跨平台

- Windows：`msvcrt.locking(..., LK_NBLCK, 1)`
- POSIX：`fcntl.flock(..., LOCK_EX | LOCK_NB)`

锁随进程退出由操作系统释放，不会留下"死锁文件"。
"""

from __future__ import annotations

import os
from pathlib import Path


class ServiceLock:
    """进程级互斥锁（按文件）。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._handle = None

    def acquire(self) -> bool:
        """尝试拿锁；成功返回 True，已有实例返回 False。"""
        if self._handle is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+", encoding="utf-8")
        try:
            handle.seek(0)
            handle.write(f"{os.getpid()}\n")
            handle.flush()
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        handle = self._handle
        self._handle = None
        if handle is None:
            return
        try:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            try:
                handle.close()
            except OSError:
                pass
