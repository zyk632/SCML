"""门禁自检（逐轮追踪）：证明「verify_trace.py」真的会红。

追踪写错时**不会崩**，只会让页面"看起来没有数据"：
    trace_not_written  根本不落盘 → 诊断功能全是空的
    secret_leak        配置快照不脱敏 → API key 原样写进库

用法：  python tools/gate_selfcheck_trace.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("trace_not_written", "★★ 追踪不落盘（页面看起来没数据）"),
    ("secret_leak", "★★ 配置快照不脱敏（API key 写进库）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("逐轮追踪", "verify_trace.py", CASES))
