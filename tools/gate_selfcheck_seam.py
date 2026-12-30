"""门禁自检（接缝端到端）：证明「verify_seam.py」真的会红。

⚠️ 这个文件存在的理由和别的自检**不一样**。

别的批次自检的是"模块内的机制会不会坏"；这里自检的是
**"跨模块的接线会不会断"** —— 而接缝正是本项目前三次缺陷的共同点：

| 次 | 接缝 | 后果 |
|---|---|---|
| 1 | `main.py` 绕过 `ScmlMind` | 助手回复不入库 |
| 2 | `ScmlMind` 没传 `condensed_store` | L2 检索/展开/教学全成死代码 |
| 3 | `verify_m1` 断言全库计数 | 有别的数据就误判 |

这四类破坏**都不抛异常、模块自测也全绿**，所以只能靠这里抓：

    ① 装配漏了浓缩层（P0-3 的正脸）
    ② 主路径退回裸 retrieve（L2 被跳过）
    ③ 浓缩层记录字段不同形（main.py 打印时 TypeError）
    ④ 检索照常但没把记忆拼进 prompt（"检索到了却没注入"）

用法：  python tools/gate_selfcheck_seam.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("drop_condensed_store", "ScmlMind 装配时漏了 condensed_store（P0-3 正脸）"),
    ("bypass_layered", "主路径退回裸 retrieve()（L2 被整个跳过）"),
    ("shape_none_fields", "浓缩层记录分项字段是 None（main.py 打印会崩）"),
    ("skip_memory_injection", "检索照常但没把记忆拼进 prompt（注入漏了）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("接缝端到端", "verify_seam.py", CASES))
