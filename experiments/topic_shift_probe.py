"""量化：用户跳话题时，`history[-6:]` 里的上下文到底有多不相关？

用户 2026-10-17 提的问题：

> 用户在同一个会话内的话……很有可能上下文是一点关系没有的。
> 因为我自己聊天就是这样的：你在回答完之后，可能突然就跳到另一个话题上了。
> 包括突然提起以前的事。你该怎么解决提示词的问题？这个时候上下文就没用了。

这个脚本只用**本地嵌入**（不调 LLM、零成本），把"有多不相关"测成数字。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

from embedding import LocalEmbedder, cosine_similarity  # noqa: E402


def main() -> int:
    emb = LocalEmbedder()

    # 模拟一个会话：3 轮某门课 → 突然跳到吃饭
    history = [
        "我某门课作业第 3 题算不出来，条件概率老是绕晕",
        "条件概率要先把样本空间画清楚，再套贝叶斯公式",
        "我用贝叶斯算了一遍，结果和答案差一点，是不是先验写错了",
        "先验写错很常见，你把你写的先验发我看看",
        "好，我发你。对了，今天食堂有什么菜",
        "食堂今天有红烧肉和清蒸鱼",
    ]
    queries = {
        "同话题": "那贝叶斯公式的先验到底怎么定",
        "跳食堂": "今天食堂有什么菜",
        "问天气": "明天会下雨吗",
        "提旧事": "你还记得我上次说的那个申请计划吗",
    }

    vectors = {q: emb.embed(q) for q in queries.values()}
    print("=" * 74)
    print("每条历史 × 每种查询的语义相似度")
    print("=" * 74)
    head = f"{'历史内容':<40}" + "".join(f"{name:>9}" for name in queries)
    print(head)
    print("-" * len(head))
    for item in history:
        vec = emb.embed(item)
        line = f"{item[:20]:<40}"
        for q in queries.values():
            line += f"{cosine_similarity(vec, vectors[q]):>9.3f}"
        print(line)

    print()
    print("=" * 74)
    print("跳话题时的关键问题：最近 6 条里，最相关的那条有多高？")
    print("=" * 74)
    for name in ("同话题", "跳食堂", "问天气", "提旧事"):
        qvec = vectors[queries[name]]
        scores = sorted(
            (cosine_similarity(emb.embed(h), qvec), h) for h in history
        )[::-1]
        top = scores[0]
        second = scores[1]
        avg = sum(s for s, _ in scores) / len(scores)
        print(f"\n【{name}】{queries[name]}")
        print(f"  最高: {top[0]:.3f}  {top[1][:34]}")
        print(f"  次高: {second[0]:.3f}  {second[1][:34]}")
        print(f"  平均: {avg:.3f}")
        # 如果把这 6 条全塞进 prompt，有几条算"明显无关"（<0.30）
        noise = sum(1 for s, _ in scores if s < 0.30)
        print(f"  6 条里 <0.30 的有 {noise} 条（这些是纯噪音）")

    print()
    print("=" * 74)
    print("结论")
    print("=" * 74)
    print("1. 同话题时，历史和查询的相似度明显更高 —— 上下文有用")
    print("2. 跳话题时，历史里绝大多数条目相似度很低 —— 上下文是噪音")
    print("3. 所以'无条件塞最近 6 条'在跳话题时是纯浪费 + 可能误导")
    return 0


if __name__ == "__main__":
    sys.exit(main())
