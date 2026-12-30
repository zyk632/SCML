"""门禁自检（共享/私有记忆）：证明 verify_shared_memory.py 真的会红。

两个危险方向：
    shared_not_merged    共享库根本没合并（“继承”只是说法）
    shared_beats_private 共享压过私有（子类没有覆盖父类）

用法：  python tools/gate_selfcheck_shared_memory.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("shared_not_merged", "★★ 共享库没合并（“继承”只是说法）"),
    ("shared_beats_private", "★★ 共享压过私有（子类没覆盖父类）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("共享/私有记忆", "verify_shared_memory.py", CASES))
