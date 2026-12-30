"""门禁自检（打包层）：证明 `verify_service.py` 真的会红。

    serial_dispatch       退回单 worker（一个人慢、所有人等）
    no_per_chat_serial    同一会话也并发（回复顺序乱、历史交错）
    no_drain              close 不等在途任务（停机丢消息）
    silent_drop           队列满时静默丢弃（不计数、不告警）

用法：  python tools/gate_selfcheck_service.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("serial_dispatch", "★★★ 退回单 worker（3~4 人互相等）"),
    ("no_per_chat_serial", "★★ 同一会话并发（顺序乱）"),
    ("no_drain", "★★ 停机不等在途任务（丢消息）"),
    ("silent_drop", "★★ 队列满静默丢弃（不告警）"),
    ("no_split", "★★ 一整段塞进一个气泡（用户首测反馈）"),
    ("no_idle_consolidation", "★★ 定时巩固永远不跑（服务挂着不长 L2）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("打包层（并发/排空/状态）", "verify_service.py", CASES))
