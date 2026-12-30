"""能不能用**已有的话题分段**（`memory/segmenter.py`）解决"跳话题时上下文是噪音"？

用户 2026-10-17 的问题：

> 用户在同一个会话内的话……很有可能上下文是一点关系没有的。
> 因为我自己聊天就是这样的：你在回答完之后，可能突然就跳到另一个话题上了。

## 为什么想到复用分段器

`memory/segmenter.py` 用的是**相邻相似度落差**（而不是绝对阈值），
它自己的注释就写着：

> 用**相对**落差而不是**绝对**阈值，正是为了绕开"分数被压扁"这个问题 ——
> 分数整体偏低无所谓，**只要话题切换处的落差相对更大**就能被切出来。

而我刚实测到：中文短句的余弦**确实被压扁**（无关内容也有 0.43~0.49），
所以绝对阈值不可靠。**分段器正好对症。**

## 这个脚本验什么

1. 跳话题时，分段器能不能把新话题切成**新段**？
2. 同话题时，会不会被错误切开？
3. 如果按"只注入同段历史"来做，能省掉多少条噪音？

只用本地嵌入，不调 LLM。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

from embedding import LocalEmbedder  # noqa: E402


def main() -> int:
    emb = LocalEmbedder()

    # 一个会话：3 轮某门课 → 突然跳到吃饭
    turns = [
        ("user", "我某门课作业第 3 题算不出来，条件概率老是绕晕"),
        ("assistant", "条件概率要先把样本空间画清楚，再套贝叶斯公式"),
        ("user", "我用贝叶斯算了一遍，结果和答案差一点，是不是先验写错了"),
        ("assistant", "先验写错很常见，你把你写的先验发我看看"),
        ("user", "好，我发你。对了，今天食堂有什么菜"),
        ("assistant", "食堂今天有红烧肉和清蒸鱼"),
    ]

    # 四种"当前问题"：同话题 / 跳食堂 / 问天气 / 提旧事
    cases = [
        ("同话题（继续某门课）", "那贝叶斯公式的先验到底怎么定"),
        ("跳话题（问食堂）", "今天食堂有什么菜"),
        ("跳话题（问天气）", "明天会下雨吗"),
        ("突然提旧事", "你还记得我上次说的那个申请计划吗"),
    ]

    print("=" * 76)
    print("用话题分段器判断『当前问题属于哪一段』")
    print("=" * 76)

    from memory.segmenter import segment_records

    for label, question in cases:
        # 把历史和当前问题拼成一条时间序列，让分段器切
        records = [
            {"id": f"h{i}", "content": text, "type": role}
            for i, (role, text) in enumerate(turns)
        ] + [{"id": "cur", "content": question, "type": "user"}]

        segments = segment_records(records, embedder=emb)
        # 找当前问题落在第几段
        cur_seg = None
        for seg in segments:
            for rec in seg.records:
                if rec["id"] == "cur":
                    cur_seg = seg.index
        # 统计：和当前问题同段的**历史**有几条
        same_seg_hist = []
        for seg in segments:
            if seg.index != cur_seg:
                continue
            for rec in seg.records:
                if rec["id"] != "cur":
                    same_seg_hist.append(rec["content"])

        print(f"\n【{label}】{question}")
        print(f"  切出 {len(segments)} 段；当前问题在第 {cur_seg} 段")
        for seg in segments:
            texts = [r["content"][:22] for r in seg.records]
            mark = " ← 当前问题在这段" if seg.index == cur_seg else ""
            print(f"    段{seg.index}（{len(seg.records)} 条）: {texts}{mark}")
        print(f"  → 若只注入『同段历史』：保留 {len(same_seg_hist)} 条，"
              f"滤掉 {len(turns) - len(same_seg_hist)} 条")
        if same_seg_hist:
            for item in same_seg_hist:
                print(f"      保留: {item[:38]}")

    print()
    print("=" * 76)
    print("结论怎么看")
    print("=" * 76)
    print("· 同话题时，当前问题应和前面的轮次在同一段 → 上下文全保留")
    print("· 跳话题时，当前问题应单独成段 → 旧上下文自动被滤掉")
    print("· 如果四种情况都切在同一段，说明分段器在这个尺度上分不出来（要调落差阈值）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
