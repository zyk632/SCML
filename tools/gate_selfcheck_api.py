"""门禁自检（管理 API）：证明「verify_api.py」真的会红。

危险方向：
    api_no_auth           设了 token 也不检查 → 局域网谁都能改人格/停服
    api_dry_run_applies   dry-run 直接执行 → 预览一次就生效

用法：  python tools/gate_selfcheck_api.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("api_no_auth", "★★ 鉴权失效（谁都能调写接口）"),
    ("api_dry_run_applies", "★★ dry-run 直接执行（预览等于改完）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("管理 API", "verify_api.py", CASES))
