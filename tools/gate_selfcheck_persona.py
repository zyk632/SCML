"""门禁自检（人格）：证明「verify_persona.py」真的会红。

人格的两个危险方向（都是"看起来没问题但会悄悄坏"）：

    persona_overrides_rules   人设说"我是条鱼"，于是"记忆里没有就说不知道"被吃掉
    persona_into_memory       模型对用户说"你之前提过你是条鱼"（人设冒充用户事实）
    persona_missing_crash     人格文件坏了就整个起不来（装饰物不该有这种权力）

用法：  python tools/gate_selfcheck_persona.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("persona_overrides_rules", "★★ 人格放到最前面（覆盖记忆规则）"),
    ("persona_into_memory", "★★ 人格混进记忆段（人设冒充用户事实）"),
    ("persona_missing_crash", "★ 人格找不到就抛异常（装饰物不该有这种权力）"),
    ("emote_expand_all_platforms", "★★★ 所有平台都展开 CQ 码（飞书会乱码）"),
    ("emote_silent_swallow", "★★ 不认识的表情标记被静默删掉（用户看到断句）"),
    ("no_side_chat", "★★ 内心戏/碎碎念被关掉（说加了实际没加）"),
    ("no_soften_ack", "★★ 只回一个『嗯』（用户明确要求用『嗯嗯』）"),
    ("no_casual_trim", "★★ 闲聊长回复不截（真机又会大段大段）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("人格", "verify_persona.py", CASES))
