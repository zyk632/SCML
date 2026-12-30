"""门禁自检（原理举例注入）：证明「verify_teaching.py」真的会红。

教学这一块最容易悄悄坏掉的是这四类（都**不抛异常**）：

    ① **分组用 normalize 而不是 resolve** → 别名实例归不到主名原理下，
       跨域例子漏掉，教学只剩一个领域（**这个错我犯过四次**）
    ② **不铺开领域** → 例子全来自同一领域，"跨域"这个教学要点没了
    ③ **每轮都教学** → 违背用户"后续不再加入（会占上下文）"的要求
    ④ **关掉开关还注入** → 后期白占上下文

②最阴：它**看起来在教学**（有原理、有例子、格式正确），
只是例子恰好同域 —— 模型学到的印象是"这条原理是数学里的技巧"，
**恰恰教反了**。

用法：  python tools/gate_selfcheck_teaching.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("no_alias_grouping", "分组用 normalize（别名实例归不到主名原理）"),
    ("no_diversity", "不铺开领域（教成了'这是数学技巧'）"),
    ("always_teach", "每轮都教学（用户要求后期不再加入）"),
    ("teaching_when_off", "关掉开关仍注入（后期白占上下文）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("原理举例注入", "verify_teaching.py", CASES))
