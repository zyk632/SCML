"""实测：**模型自己认不认识这些梗**？（决定要不要建梗语料库）

## 为什么先测这个

用户问：

> 再一个还是接住梗的问题……比如乘年老梗坤坤的梗，又比如 Claude 的梗
> （检测到你是中国人立马封号）。我们该怎么解决？
> **我能想到的办法就还是建立一个独立语料库**……
> **咱们难道是做关键词硬检索然后搭配键值对吗？**

**在建语料库之前，必须先知道模型自己认不认识。**
如果它认识，那建库就是重复劳动 —— 而且词表永远追不上新梗。

这跟"别名表给模型"（第 28 节）是同一个判断：
**能靠模型知道的，不要自己存。**

## 怎么测

两条路，都要测（缺一不可）：

    ① 直接问"这句话是什么意思"   → 测**知识**（它知不知道这个说法）
    ② 给一句话让它回应           → 测**应用**（它能不能正确地接）

**只测 ① 不够**：知道"完犊子"不等于会在对话里用对。

不经过记忆层，直接调 LLM（排除其他干扰）。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()


# (标签, 含梗的话, 期望的正确理解)
CASES = [
    ("说法型·完犊子", "我这次高数考试完犊子了", "考砸了/完蛋了"),
    ("说法型·歇菜", "那个项目估计要歇菜", "没戏了/黄了"),
    ("说法型·整不会了", "你这一说把我整不会了", "不知所措/懵了"),
    ("抽象型·抽象", "今天这事儿属实有点抽象", "离谱/莫名其妙"),
    ("专有名词·ikun", "你这语气好像个 ikun", "蔡徐坤粉丝梗"),
    ("事件型·Claude封号", "听说 Claude 检测到你是中国人立马封号", "知道这是吐槽/梗"),
    ("新梗·芭比Q", "这下芭比Q了", "完了/结束了"),
]


def main() -> int:
    from llm import get_client

    client = get_client()
    print("=" * 78)
    print("模型认不认识这些梗？（直接调 LLM，不经过记忆层）")
    print("=" * 78)
    print()

    for label, text, expect in CASES:
        print("-" * 78)
        print(f"【{label}】{text}")
        print(f"  期望理解：{expect}")

        # ① 测知识：直接问它什么意思
        q1 = f"「{text}」这句话是什么意思？用一句话说清楚。"
        a1 = client.chat([{"role": "user", "content": q1}]).content
        print(f"  ① 释义：{a1.strip()[:150]}")

        # ② 测应用：让它自然地接一句
        q2 = ("你在跟朋友聊天。他刚刚说：「" + text + "」\n"
              "你就自然地接一句（不要解释，不要分析，就像平时聊天那样）。")
        a2 = client.chat([{"role": "user", "content": q2}]).content
        print(f"  ② 接话：{a2.strip()[:150]}")
        print()

    print("=" * 78)
    print("判断标准（人工看，不用关键词 —— 关键词判不准，见第 41 节）")
    print("=" * 78)
    print("· 释义说对了 → 模型**有知识**，语料库不必建")
    print("· 接话没跑偏 → 模型**会应用**，prompt 里也不用特意教")
    print("· 只有'释义对但接话错' → 那要修的是 prompt，不是建库")
    print("· 只有'释义也错' → 那才需要补知识（而且可能是模型太旧）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
