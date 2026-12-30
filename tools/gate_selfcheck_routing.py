"""门禁自检（记忆路由）：证明 verify_routing.py 真的会红。

三个危险方向：
    always_skip_memory        全判"不用记忆" → 该翻记忆时也不翻
    never_skip_memory         全判"要记忆"   → 寒暄也白跑检索
    domain_means_standalone   看到"代码/数学"就判自足 → "这个代码继续"被判死（P1-1）

用法：  python tools/gate_selfcheck_routing.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("always_skip_memory", "★★ 所有句子都判成不用记忆（该翻的时候也不翻）"),
    ("never_skip_memory", "★★ 所有句子都判成要记忆（寒暄白跑检索）"),
    ("domain_means_standalone",
     "★★ 领域词 = 自足（「这个代码继续」「数学复习计划呢」被判成不检索）"),
    ("title_alone_reuses",
     "★★ 标题字面重合就归旧线（软信号单独决定，噪声词会把消息全吸进去）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("记忆路由", "verify_routing.py", CASES))
