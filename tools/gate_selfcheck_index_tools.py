"""门禁自检（索引工具）：证明「verify_index_tools.py」真的会红。

索引工具最容易悄悄坏掉的是这四类（都是"不抛异常、只会让结果悄悄变错"）：
    ① 时间区间的基准时刻被忽略（用真实当前时间 → 结果不可复现）
    ② 缺时间戳的记录被当成"时间不符"滤掉（假过滤，会无差别杀历史记录）
    ③ 判定依据不区分（把"定义"和"相似度"混在一起 → 精确判定表达不出来）
    ④ 组合器忘了逐级传递（每级都从原始集合开始，砍空间失效）

用法：  python tools/gate_selfcheck_index_tools.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("ignore_now", "时间区间忽略基准时刻（结果不可复现）"),
    ("drop_missing_ts", "缺时间戳被当成时间不符（假过滤）"),
    ("no_evidence", "判定依据不区分（定义与相似度混在一起）"),
    ("no_cascade", "组合器每级都从原始集合开始（砍空间失效）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("索引工具", "verify_index_tools.py", CASES))
