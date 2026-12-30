"""门禁自检（工作集 CLOCK）：证明「verify_thread_clock.py」真的会红。

CLOCK 写错时**不会崩**，只会让"该收的没收到、不该收的被收走" ——
用户看到的是"它怎么把刚才那件事忘了"。

三个危险方向：
    no_second_chance       扫描不看温度、直接收第一条（退化成 FIFO）
    no_decay_on_swap_in    换入新线不降温（全员满格，第二次机会用不掉）
    victim_never_retires   候补区永不遣送（长成第二个主集）

用法：  python tools/gate_selfcheck_thread_clock.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("no_second_chance", "★★ 扫描不看温度（刚提过的线被新线挤掉）"),
    ("no_decay_on_swap_in", "★★ 换入不降温（全员满格，第二次机会永远用不掉）"),
    ("victim_never_retires", "★★ 候补区永不遣送（长成第二个主集）"),
    ("heap_never_confirms", "★★ 候选线永不确认（连说两句变成两条垃圾线）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("工作集 CLOCK", "verify_thread_clock.py", CASES))
