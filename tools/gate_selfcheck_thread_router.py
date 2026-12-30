"""门禁自检（话题归属判断）：证明「verify_thread_router.py」真的会红。

这一批的特别之处：`thread_router` 是**纯规则**，不会崩、不会抛异常 ——
所以它写错了只会**悄悄判错**。而判错的两种代价**不对称**：

    把新话题**误归**旧线 → 污染旧线语义，而且很难发现   ❌ 严重
    把旧话题**误开**新线 → 多一条线，用户下次能切回来   ✅ 可纠正

所以本批的注入重点不是"判得准不准"，而是**"判不准时够不够保守"**：
判不出来要**问用户**，而不是瞎猜或硬归旧线。

用法：  python tools/gate_selfcheck_thread_router.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("no_transition_check", "去掉转折词判断（'对了'会被当成承接当前线）"),
    ("referent_returns_new", "★ 有指代但判不出来时**直接开新线**（丢掉'问用户'）"),
    ("fallback_to_old_thread", "★ 判不出来就**硬归当前主线**（把新话题污染进旧线）"),
    ("no_weak_referent", "去掉弱指代（'那件事'被当成承接，而不是要问用户）"),
    ("no_recent_referent", "去掉'刚才/继续'（紧接当前的话被误判成要问用户）"),
    ("entity_tie_picks_first", "实体并列时随便选一个（而不是要求澄清）"),
    ("no_continuity", "★ 关掉连续性（顺着讲的话被拆成新线）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("话题归属判断", "verify_thread_router.py", CASES))
