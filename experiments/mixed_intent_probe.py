"""实测：用户一轮里说两件事（回应正事 + 顺带吐槽），模型会不会漏掉一件？

用户 2026-10-17 提的场景（原话）：

> 我聊天的时候还会一次性说两种话题。
> 比如我在回应你的时候，又给你发了张图片，和你吐槽这个人好傻逼。
> 你又该怎么办？

## 为什么这个比"跳话题"难

跳话题是**先后**：先聊 A，然后跳到 B。
这个是**同时**：一轮里同时有 A 和 B，而且 A 可能是"继续之前的讨论"，B 是"附带的情绪分享"。

## 这个脚本验什么

1. 现状下（prompt 里没有"多话题"要求），模型会不会漏掉其中一件？
2. 聚合多条消息时（纯换行拼接），会不会被当成"一段话"？

只用真实 LLM（会花钱），约 3~4 次调用。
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

import config  # noqa: E402


CASES = [
    (
        "单条混合意图（一个问题 + 一句吐槽）",
        "某门课的先验到底怎么定？对了，你看这人发的东西，好傻逼啊。",
        ["先验", "傻逼"],       # 至少要碰到这两件
    ),
    (
        "聚合后的混合意图（三条消息拼一起）",
        "我某门课那个先验又算错了\n就是贝叶斯那个公式\n这老师讲课真的好无聊",
        ["先验", "无聊"],       # 一件正事 + 一件吐槽
    ),
    (
        "情绪为主，带一点问题",
        "气死我了，今天面试官问的问题特别离谱，你说这种情况我该不该投诉",
        ["投诉", "气"],
    ),
]


def coverage(answer: str, markers: list[str]) -> dict[str, bool]:
    return {m: (m in answer) for m in markers}


def main() -> int:
    from embedding import LocalEmbedder
    from llm import get_client
    from memory.scml_mind import build_mind

    print("=" * 76)
    print("混合意图覆盖实验（真实模型，会花钱）")
    print("=" * 76)
    print(f"LLM = {config.LLM_BACKEND} / {config.LLM_MODEL}")
    print()

    llm = get_client()
    emb = LocalEmbedder()
    mind = build_mind(str(DATA / "mixed.db"), llm_client=llm, embedder=emb)

    total = 0
    covered = 0
    for label, text, markers in CASES:
        print("-" * 76)
        print(f"【{label}】")
        print(f"  输入：{text}")
        ans = mind.answer(text, session_id="mixed")
        reply = ans.reply or ""
        print(f"  回答（前 260 字）：")
        for line in reply[:260].splitlines():
            print(f"    {line}")
        hit = coverage(reply, markers)
        print(f"  覆盖检查：{[f'{m}:{hit[m]}' for m in markers]}")
        total += 1
        if all(hit.values()):
            covered += 1
        m = ans.metrics or {}
        print(f"  tokens: prompt={m.get('token_usage', {}).get('prompt')} "
              f"completion={m.get('token_usage', {}).get('completion')}　"
              f"耗时 {m.get('latency_ms', 0) / 1000:.1f}s")
        print()

    print("=" * 76)
    print(f"覆盖：{covered}/{total} 个场景**两件事都回应到了**")
    print("=" * 76)
    if covered < total:
        print("→ ⚠️ 有漏答。现在的 prompt 里**没有要求覆盖所有话题**，需要补。")
    else:
        print("→ 本轮样本里没漏。但样本只有 3 条，不能证明它稳定不漏。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
