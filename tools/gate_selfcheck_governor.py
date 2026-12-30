"""门禁自检（检索参数治理）：证明「verify_governor.py」真的会红。

这一批防的是三类"旋钮失灵"——都**不抛异常、只让约束静默失效**：

    ① **冷却期形同虚设** → 参数被频繁改，而"改了要等一段时间才看得出效果"，
       于是永远在追噪声（用户明确要求"不推荐 AI 可以乱改"）
    ② **紧急机会无限** → 冷却期等于不存在（配额是紧急通道，设计上就该用得憋屈）
    ③ **越界被夹紧而不是拒绝** → 一种**静默失败**：调用方以为改成功了，
       实际值和他要的不一样

③ 最阴：它把"我不允许你这么做"变成"我悄悄替你改了" ——
而参数改动**必须在审计里留下真实值**，否则以后出问题查不出原因。

用法：  python tools/gate_selfcheck_governor.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("no_cooldown", "★ 冷却期形同虚设（任何时刻都能改参数）"),
    ("unlimited_force", "★ 紧急机会无限（配额失效，冷却期等于不存在）"),
    ("clamp_instead_of_reject", "★ 越界被夹紧而不是拒绝（静默失败）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("检索参数治理", "verify_governor.py", CASES))
