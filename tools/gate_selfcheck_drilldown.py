"""门禁自检（溯源）：证明「verify_drilldown.py」真的会红。

这一批最怕的不是"溯源失败"（那会退回向量下钻，兜底还在），
而是**"溯源看起来成功、但悄悄少了几条"** ——
调用方会以为"我拿全了这结论的所有来源"。

所以注入都是冲着"骗过调用方"去的：

    trace_silent_missing   找不到的 id 不报 → "以为拿全了"
    trace_ignores_order    顺序乱 → 拿回来的原文不是材料原顺序
    no_trace               溯源失效 → 退回"再查一遍"，说不清从哪来

用法：  python tools/gate_selfcheck_drilldown.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("trace_silent_missing", "★★★ 找不到的 id 静默跳过（'以为拿全了来源'）"),
    ("trace_ignores_order", "★★ 溯源顺序乱了（不是材料原来的顺序）"),
    ("no_trace", "★★ 溯源失效（退回'再查一遍'，说不清从哪来）"),
    ("semantic_uses_provenance", "★★ 语义下钻偷偷换回溯源（两条路径混了）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("溯源（L2 → L0）", "verify_drilldown.py", CASES))
