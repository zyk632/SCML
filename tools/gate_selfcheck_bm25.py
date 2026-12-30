"""门禁自检（关键词路）：证明「verify_bm25.py」真的会红。

BM25 最容易悄悄坏掉的是这五类（都是"不抛异常、只会让排序悄悄变错"）：
    ① IDF 用了经典写法 → 高频词给负分 → **出现该词反而扣分**
    ② 丢了词频饱和 → 重复堆词就能霸榜
    ③ 丢了长度归一 → 长文档天然占优
    ④ 融合前不归一 → BM25（无上界）单方面压倒余弦（0~1）
    ⑤ **算法对了但没接线** → 回答路径还在用纯向量（2026-10-25 之前的真实状态）

用法：  python tools/gate_selfcheck_bm25.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("negative_idf", "IDF 用经典写法（高频词给负分，出现反而扣分）"),
    ("no_saturation", "丢了词频饱和（堆词就能霸榜）"),
    ("no_length_norm", "丢了长度归一（长文档天然占优）"),
    ("no_normalize_blend", "融合前不归一（BM25 压倒余弦）"),
    ("keyword_not_wired", "★ 算法对了但回答路径没接线（纯向量）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("关键词路", "verify_bm25.py", CASES))
