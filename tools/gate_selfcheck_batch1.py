"""门禁自检（批次 1）：证明「verify_batch1.py」真的会红。

做法：用环境变量 SCML_INJECT 让被测脚本注入一个错值，看它有没有真的报错。
      注入只发生在子进程里，不改源码、不污染当前进程。

用法：  python tools/gate_selfcheck_batch1.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

# 每一种注入都配一句话说明"这条门禁在防什么"
CASES: list[tuple[str, str]] = [
    ("retrieval_w1", "检索权重被写错（公式系数漂了）"),
    ("retrieval_w2", "近因权重被清零（近因机制失效）"),
    ("model", "模型名写回已停用的 deepseek-chat（会 404）"),
    ("strong_feature", "强开关被当成弱开关用（bool/float 混淆）"),
    ("feature_count", "FEATURE_* 开关位少了一个（建位不全）"),
    ("log_insert_or_replace", "★ P1-9：日志层改回 INSERT OR REPLACE（重复 id 静默覆盖、历史被替换）"),
    ("migrations_not_idempotent", "★ P1-10：迁移不看版本记录（每次打开都重跑）"),
    ("no_check_constraints", "★ P1-10：新库去掉 CHECK（绕过 add() 就能写脏数据）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("批次 1", "verify_batch1.py", CASES))
