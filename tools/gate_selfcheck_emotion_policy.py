"""门禁自检（情绪状态与策略）：证明「verify_emotion_policy.py」真的会红。

这一批防的是三类"语法合法、语义反了"的错 —— 它们都不会抛异常，
只会**悄悄算错**，然后表现为"她性格怪怪的"，而不是一个 bug：

    sign 当成事件好坏    → 被骂之后消极度反而下降
    单位不换算           → 一次事件顶满整根轴（看起来像"她脾气太暴"）
    闸门被夹取抬回去     → 许可为 0 时照样贫嘴

三种错都**不会有任何报错**，所以只能靠注入证明门禁抓得住。

用法：  python tools/gate_selfcheck_emotion_policy.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("no_center", "★★ 零中心失效（中性不再等于'不改变行为'）"),
    ("sentiment_sign", "★★ sign 当成事件好坏（被骂之后消极度反而下降）"),
    ("magic_units", "★★★ 单位不换算（一次事件顶满整根轴）"),
    ("count_float", "★ 计数量允许插值（出现'接了 1.37 次梗'）"),
    ("no_resistance", "★ 去掉阻力（连推几次就贴到上界）"),
    ("mask_ignored", "★★ 掩码不生效（用户低落时照样骂）"),
    ("no_clamp", "★ 权重不夹取（多个极端维度能把动作抬到 2.5 / 压到 0.3）"),
    ("interaction_sign", "★★ 交互符号反了（互补被写成替代：'好感高时被骂更伤'）"),
    ("ignore_must_act", "★★★ 场合的 must_act 不生效（越界追问会被当成求解来回答）"),
    ("override_ignored", "★★★ 覆盖文件不生效（governor 改了、审计记了，但引擎还用旧值）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("情绪状态与策略", "verify_emotion_policy.py", CASES))
