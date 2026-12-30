"""门禁自检（图展开）：证明「verify_thread_graph.py」真的会红。

图展开**不会崩**（只查库、算数），写错了只会**悄悄取错事件点** ——
而错的事件点会进 prompt，用户会看到"它记住了不该记的东西"。

三条最容易错、也最致命的：

    距离算成"同线往回 1 条 = 1 步"   → **支线永远在半径外**
    忽略 max_radius                   → 半径失去意义，等于全库召回
    updated_at 不跟着消息走            → 同距离排序错（最近说的排不到前面）

用法：  python tools/gate_selfcheck_thread_graph.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("distance_off_by_one", "★★ 距离算错（'同线往回 1 条'变成 1 步 → 支线被挤出半径）"),
    ("no_active_priority", "★ 抹掉 active 标志（当前主线不再优先）"),
    ("no_radius_limit", "★ 忽略 max_radius（半径失去意义）"),
    ("ingest_doesnt_touch_thread", "★ updated_at 不跟消息走（同距离排序错）"),
    ("reversed_thread_order", "★ 线的顺序反转（'最近说过'排不到前面）"),
    ("expand_raises", "★ 图展开直接崩（'永不抛异常'的承诺失效）"),
    ("no_working_set", "★★ 忽略工作集上限（50 条线时半径 1 爆掉）"),
    ("review_creates_thread",
     "★★ 回顾型判不出来（「我最近有点乱」每问一次多一条垃圾线，挤掉真工作集）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("图展开", "verify_thread_graph.py", CASES))
