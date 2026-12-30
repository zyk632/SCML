"""门禁自检（人格漂移护栏）：证明「verify_persona_drift.py」真的会红。

危险方向：
    assistant_weight_off     助手原话不再降权 → 自证闭环回来（人格越聊越固化）
    style_card_not_flagged   风格卡判定失效 → "助手如何自嘲"的卡照常全权参与检索

用法：  python tools/gate_selfcheck_persona_drift.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("assistant_weight_off", "★★ 助手原话不降权（自证闭环）"),
    ("style_card_not_flagged", "★★ 风格卡判定失效（人格卡全权参与检索）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("人格漂移护栏", "verify_persona_drift.py", CASES))
