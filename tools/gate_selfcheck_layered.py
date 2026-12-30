"""门禁自检（分层检索）：证明「verify_layered_retrieval.py」真的会红。

分层检索最容易悄悄坏掉的是这四类（都**不抛异常**）：
    ① L2 命中却仍然下钻 L0 —— 浪费上下文，"压缩"白做
    ② 横向展开不封顶 —— 同原理几十个实例全带上来，把上下文撑爆
    ③ 兄弟项不打折 —— "同族"顶到"直接命中"前面，等于降级
    ④ 不给浓缩层时行为变了 —— 破坏 M1 的向后兼容

用法：  python tools/gate_selfcheck_layered.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("always_drilldown", "L2 命中仍下钻（压缩白做、白占上下文）"),
    ("no_expand_cap", "横向展开不封顶（上下文被同族实例撑爆）"),
    ("no_sibling_discount", "兄弟项不打折（同族顶到直接命中前面）"),
    ("break_backward_compat", "不给浓缩层时行为变了（破坏 M1 兼容）"),
    ("touch_l0_ids", "★★ 把 L0 的 memory_ids 当 L2 ID（α 复活回路接错）"),
    ("sibling_ignores_query", "★★ 兄弟项不看自己的 query 相似度（同原理乱扩散）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("分层检索", "verify_layered_retrieval.py", CASES))
