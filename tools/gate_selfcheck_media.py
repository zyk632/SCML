"""门禁自检（媒体理解）：证明 `verify_media.py` 真的会红。

    no_vision       看图返回空（假装看了，其实没看）
    no_cache        缓存永远 miss（同一张图反复下载/反复收费）
    link_dropped    链接解析永远失败（用户分享的链接被静默丢掉）

用法：  python tools/gate_selfcheck_media.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("no_vision", "★★ 图片没送进视觉模型（嘴硬说能看）"),
    ("no_cache", "★★ 同一张图反复下载/反复收费"),
    ("link_dropped", "★★ 用户分享的链接被静默丢掉"),
    ("vision_budget_too_low", "★★ 视觉预算 600 被 reasoning 吃光（又说看不见）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("媒体理解（图片/链接）", "verify_media.py", CASES))
