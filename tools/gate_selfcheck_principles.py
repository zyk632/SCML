"""门禁自检（原理名归一化）：证明「verify_principles.py」真的会红。

归一化最容易悄悄坏掉的是这四类（都**不抛异常**）：

    ① **别名表失效** → "避实击虚"再也回不到"扬长避短"，跨域等价类断掉
    ② **子串方向写反** → 短名匹配到长名，把**意思相反**的两条并成一个（最危险）
    ③ **不剥 Markdown 标记** → 清单里的 `**扬长避短**` 永远匹配不上
    ④ **未命中时硬并** → 所有新道理被吞进第一条原理，学习能力归零

② 是真正的陷阱：它**看起来像在正常工作**（匹配率还变高了），
实际是把"先验证再投入"和"先投入再验证"合并了。所以必须有一条对抗用例守着它。

用法：  python tools/gate_selfcheck_principles.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("no_alias", "别名表失效（同义写法回不到主名）"),
    ("aggressive_substring", "子串方向写反（错误合并相反的道理）"),
    ("no_markdown_strip", "不剥 Markdown 标记（清单名永远匹配不上）"),
    ("hard_merge_unknown", "未命中时硬并（新道理被吞掉）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("原理名归一化", "verify_principles.py", CASES))
