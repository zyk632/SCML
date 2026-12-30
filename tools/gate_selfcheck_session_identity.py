"""门禁自检（会话身份）：证明 verify_session_identity.py 真的会红。

危险方向：
    reset_uses_turns        退回“session_id = im-{chat}-r{turns}”
                            → 两次同样长度的会话碰撞
    thread_query_oldest_first
                            按线取历史时按**升序**取 limit 条（"最早那批"）
                            → 线上超过 limit 后回答像失忆，且不报错
    migration_no_backfill   只加 thread_id 列、不从 meta 回填
                            → 老库整条线的原文对新代码不可见，且不报错

用法：  python tools/gate_selfcheck_session_identity.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("reset_uses_turns", "★★ session_id 由 turns 推导（相同长度会话碰撞）"),
    ("thread_query_oldest_first",
     "★★ 按线取成“最早那批”（长线上回答像失忆，不报错）"),
    ("migration_no_backfill",
     "★★ 迁移只加列不回填（老库的线历史整条看不见）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("会话身份", "verify_session_identity.py", CASES))
