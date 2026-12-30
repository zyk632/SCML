"""门禁自检（实体抽取）：证明「verify_entity_extractor.py」真的会红。

这一批的特别之处：实体抽取**抽错了不会崩**，只会**悄悄污染话题线**。

判错的代价**不对称**（同第 43.4 的"宁漏不误"）：

    误抽（把"今天"当实体）  → 把不相干的线连起来，**污染且难发现**  ❌ 严重
    漏抽（"某公司"没抽出来）  → thread_router 走保守路径，可纠正      ✅ 可纠正

所以这里的注入**全部是"让它多抽"** —— 看测试拦不拦得住。

用法：  python tools/gate_selfcheck_entity_extractor.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("no_known_match", "去掉已知实体匹配（最可靠的那一路失效）"),
    ("quote_unbounded", "引号内容不限长度（整句被当成实体）"),
    ("english_single_char", "允许单字符英文（抽出 'a'/'b' 这种变量名噪声）"),
    ("no_dedup", "同名不去重（返回重复实体）"),
    ("allow_digits", "让纯数字也当实体（'2026' 被抽出来）"),
    ("known_single_char", "允许单字已知实体（'我'/'你' 被误命中）"),
    ("english_words_are_entities",
     "★★ 任何英文单词都算实体（英文审稿截图把线污染成垃圾场）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("实体抽取", "verify_entity_extractor.py", CASES))
