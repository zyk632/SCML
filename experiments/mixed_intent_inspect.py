"""看完整回答：prompt 加了"多话题"要求后，模型到底有没有回应那件附带的事？

只用 2 次真实调用（场景 1 和 3 —— 上一轮漏掉的那两个）。
不判定关键词，**直接打印完整回答**给人工看。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DATA = ROOT / "experiments" / "mixed_intent_data"
DATA.mkdir(parents=True, exist_ok=True)
os.environ["DATA_DIR"] = str(DATA)

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

CASES = [
    ("场景1（混合意图）", "概率论的先验到底怎么定？对了，你看这人发的东西，好傻逼啊。"),
    ("场景3（情绪+问题）", "气死我了，今天面试官问的问题特别离谱，你说这种情况我该不该投诉"),
    # ★ 副作用检查：**纯单话题**，看它会不会硬找话题、变啰嗦
    ("副作用A（纯技术单话题）", "概率论的先验到底怎么定"),
    ("副作用B（纯情绪单话题）", "今天出门踩到狗屎了，倒霉"),
]


def main() -> int:
    from embedding import LocalEmbedder
    from llm import get_client
    from memory.scml_mind import build_mind

    llm = get_client()
    emb = LocalEmbedder()
    mind = build_mind(str(DATA / "inspect.db"), llm_client=llm, embedder=emb)

    for label, text in CASES:
        print("=" * 76)
        print(f"【{label}】输入：{text}")
        print("=" * 76)
        ans = mind.answer(text, session_id="inspect")
        print(ans.reply or "(空)")
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
