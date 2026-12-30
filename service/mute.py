"""单个会话的"停服"/封禁（2026-10-27）。

## 为什么需要

用户原话：

> 貌似可以加针对单个用户的关闭服务 毕竟以后如果用的人多了
> 到时候给你聊些不好的东西咋办

整体 stop 会把所有人都停掉；这里要的是"**只停这一个 chat**"：
他发什么都被丢弃（连"我在听"都不回），但别人照常。

## 存在哪

一份全局的小 JSON：`data/service_mute.json`。

```json
{"muted": {"c2c:ABC": {"reason": "辱骂", "until": "2026-11-03T00:00:00", "at": "..."}}}
```

- `until` 为空 = 永久；到期自动失效（不需要定时任务，判的时候比一下就完了）。
- 放在 `data/` 根下（不是租户库里）：它是**运维状态**，不是用户记忆。

## 谁在用

- `service/dispatch.py` 的 `submit()`：进来先判，命中就丢弃并留痕；
- 管理页面 / `tools/mute_chat.py`：增删查。
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

import config

_FILENAME = "service_mute.json"


def mute_path() -> Path:
    """mute 文件路径：`<DATA_DIR 的上一级>/service_mute.json`。

    为什么往上跳一级：`DATA_DIR` 是**按用户**分的（`data/users/<name>`），
    而这个文件是全局运维状态，不该跟着某个租户的库走。
    """
    data_dir = Path(getattr(config, "DATA_DIR", Path("data")))
    root = data_dir.parent if data_dir.name != "data" else data_dir
    return root / _FILENAME


def _load(path: Path | None = None) -> dict[str, dict[str, Any]]:
    target = path or mute_path()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    muted = raw.get("muted") if isinstance(raw, dict) else None
    return muted if isinstance(muted, dict) else {}


def _save(muted: dict[str, dict[str, Any]], path: Path | None = None) -> None:
    target = path or mute_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(
        json.dumps({"muted": muted}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.replace(tmp, target)


def is_muted(chat_id: str, *, now: datetime | None = None,
             path: Path | None = None) -> bool:
    """这个会话现在是不是被停了。**到期自动失效**（不需要定时任务）。"""
    entry = _load(path).get(str(chat_id or ""))
    if not entry:
        return False
    until = entry.get("until")
    if not until:
        return True
    try:
        deadline = datetime.fromisoformat(str(until))
    except ValueError:
        return True
    moment = now or datetime.now(deadline.tzinfo) if deadline.tzinfo else (now or datetime.now())
    return moment < deadline


def mute(chat_id: str, *, reason: str = "", until: str | None = None,
         path: Path | None = None) -> dict[str, Any]:
    """停掉一个会话。`until` 是 ISO 时间；不传 = 永久。"""
    key = str(chat_id or "").strip()
    if not key:
        raise ValueError("chat_id 不能为空")
    muted = _load(path)
    entry = {
        "reason": str(reason or ""),
        "until": str(until) if until else None,
        "at": datetime.now().isoformat(timespec="seconds"),
    }
    muted[key] = entry
    _save(muted, path)
    return entry


def unmute(chat_id: str, *, path: Path | None = None) -> bool:
    muted = _load(path)
    existed = str(chat_id) in muted
    muted.pop(str(chat_id), None)
    _save(muted, path)
    return existed


def list_muted(*, now: datetime | None = None,
               path: Path | None = None) -> dict[str, dict[str, Any]]:
    """列出**仍然有效**的停服记录（过期的顺手剔掉，但不写回）。"""
    return {
        chat: entry
        for chat, entry in _load(path).items()
        if is_muted(chat, now=now, path=path)
    }
