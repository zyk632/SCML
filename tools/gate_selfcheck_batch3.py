"""门禁自检（批次 3）：证明「verify_batch3.py」真的会红。

批次 3 最容易悄悄写错的是**不会抛异常的那几类**：协议签名不一致（isinstance 看不出来）、
正文被思考内容顶掉、刚写的记忆没排除、空输入偷偷调 LLM。
另外还有一类是**"看不见的成本"**：前缀缓存字段没记下来 ——
于是"固定前缀能不能省钱"这个问题在项目里**无法回答**（只能推断）。

用法：  python tools/gate_selfcheck_batch3.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gate_runner import run_batch_selfcheck  # noqa: E402

CASES: list[tuple[str, str]] = [
    ("protocol", "客户端签名与协议不一致（isinstance 看不出来）"),
    ("mock_is_real", "mock 后端被换成真后端（零网络的保证没了）"),
    ("reasoning_as_content", "把思考内容当正文返回（内心独白发给用户）"),
    ("no_exclude", "检索没排除本轮刚写的那条（刚说的话被当成回忆）"),
    ("empty_calls_llm", "空输入也照调 LLM（白花钱）"),
    ("always_high_confidence", "高置信门槛被降到 0（置信度分级失效）"),
    ("drop_cache_fields", "★ 前缀缓存字段没记（看不到「省了多少钱」）"),
    ("speaker_label_wrong", "★★ 助手自己的话被标成用户说的（记忆归属错）"),
]


if __name__ == "__main__":
    sys.exit(run_batch_selfcheck("批次 3", "verify_batch3.py", CASES))
