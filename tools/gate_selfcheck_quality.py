"""门禁自检（回答质量）：证明「verify_answer_quality.py」真的会红。

危险方向：
    tics_kept          口头禅原样发给用户
    silent_on_failure  回答失败时一声不吭

用法：  python tools/gate_selfcheck_quality.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("tics_kept", "★★ 模型口头禅漏给用户"),
    ("silent_on_failure", "★★ 回答失败直接沉默"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("回答质量", "verify_answer_quality.py", CASES))
