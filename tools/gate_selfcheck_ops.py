"""门禁自检（统一写操作执行器）：证明「verify_ops.py」真的会红。

危险方向：
    ops_no_idempotency   幂等键失效 → 点两下做两遍
    ops_dry_run_applies  dry-run 直接把活干了 → 预览变成"已经改完了"

用法：  python tools/gate_selfcheck_ops.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("ops_no_idempotency", "★★ 幂等键失效（点两下做两遍）"),
    ("ops_dry_run_applies", "★★ dry-run 直接执行（预览等于改完）"),
    ("ops_confirm_unchecked", "★★ 确认时不校验指纹（看的是 A、执行的是 B）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("写操作执行器", "verify_ops.py", CASES))
