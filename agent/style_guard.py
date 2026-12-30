"""去"模型味"口头禅（2026-11-03）。

## 为什么要有这个

DeepSeek 在长对话里有一套很稳定的口头禅（"这个我认""这账我记着""我不拦你"
"说白了""话说回来"）。它们**不是这个人说话的方式**，只是模型的习惯；
聊天时出现会立刻暴露"对面是个模型"，而且用户已经明确说过受不了。

这里做**确定性过滤**（不靠模型自觉），并且在提示词里同步禁一遍：
两层的分工是——提示词让它少生成，过滤器兜住漏出来的。

## 设计原则

1. **只删"孤立的套话"**，不删有实义的词：
   - "我认" 只有在**单独成句**时才删（"我认识到这样不对"不动）；
   - "说白了" 只有**在句首**才删（"说白了这个道理" 确实该删，它是套话）；
2. 删完要做标点清理（避免 "，，" / 句首逗号 / 空行）；
3. **删空了就返回原文** —— 宁可有套话，也不能发一条空消息；
4. 每删一个都记下来（调用方可以写进 trace，便于观察还剩多少）。
"""

from __future__ import annotations

import re

# 高置信度套话：出现就删（长句在前，避免被短句先吃掉）
_HARD_TICS: tuple[str, ...] = (
    "这个我认",
    "这话我认",
    "这我认",
    "我认栽",
    "我认罚",
    "认栽",
    "这账我记着",
    "这账还挂着",
    "账我记着",
    "账还挂着",
    "这账我认",
    "话我放这儿",
    "话我搁这儿",
    "话先放这儿",
    "话说回来",
    "说白了",
    "归根结底",
    "换个角度说",
    "换个角度",
    "站在你的角度",
    "有一说一",
    "不得不说",
    "讲真",
    "说句实话",
    "说实在的",
    "这么说吧",
    "我承认",
    "我得说清楚",
    "我得把话说清楚",
    "先把话说清楚",
    "咱们把话说清楚",
    "我把话说前头",
    "这话我得说在前头",
)

# "我认"/"我服"/"你赢了" 这类太短，必须卡边界，否则会误伤正常表达
# ⚠️ "行吧" 不在此列：实测它在真实对话里很自然（"鱼片……行吧，比整条清蒸强点"），
#    删掉反而像机器人。只删明显讨好的语气词和"整句式"的套话。
_BOUNDED_TICS: tuple[str, ...] = (
    "我认", "我服", "你赢了", "好嘞", "得嘞",
    "我不拦你", "我不拦着", "我不劝你",
)

_BOUNDARY = "。！？…～!?，,、；;：: \n\t\"“”‘’()（）"
_PUNCT_ARTIFACTS = re.compile(
    r"[，,]{2,}"          # 连续逗号
    r"|^[，,、；;：:]+"     # 句首标点
    r"|[，,、；;：:]+(?=[。！？!?…])"   # 标点后面又是标点
    r"|(…{2,})[，,]"      # "……，" → "……"
    r"|([。！？!?])[，,]"  # "。，" → "。"
)


def _bounded_pattern(phrase: str) -> re.Pattern[str]:
    """短套话要求：前面是句首或标点，后面也是标点或结尾。

    ⚠️ 不能用 `(?<=^|[标点])` —— Python 的 lookbehind 必须定长，会直接报
    "look-behind requires fixed-width pattern"。改成把边界**捕获**住再放回去。
    """
    return re.compile(
        rf"(^|[{_BOUNDARY}]){re.escape(phrase)}(?=[{_BOUNDARY}]|$)"
    )


def strip_tics(text: str) -> tuple[str, list[str]]:
    """删掉口头禅，返回（新文本, 删掉的列表）。

    删空了就返回原文（不能发空消息）。
    """
    original = str(text or "")
    if not original.strip():
        return original, []

    removed: list[str] = []
    current = original

    for phrase in _HARD_TICS:
        if phrase not in current:
            continue
        # 连同它后面紧跟的逗号一起删（"说白了，…" → "…"）
        # 连同后面的语气词和逗号一起删（"账还挂着呢，" → ""）
        pattern = re.compile(rf"{re.escape(phrase)}[呢啊吧]?[，,]?")
        new_text, count = pattern.subn("", current)
        if count:
            removed.extend([phrase] * count)
            current = new_text

    for phrase in _BOUNDED_TICS:
        pattern = _bounded_pattern(phrase)
        new_text, count = pattern.subn(r"\1", current)
        current = new_text
        # 只删语气词/标点的残句（"我认。" → "。"）也要清掉
        current = re.sub(r"(?m)^[，,。；;：:、\s]+$", "", current)
        if count:
            removed.extend([phrase] * count)
            current = new_text

    if not removed:
        return original, []

    current = _PUNCT_ARTIFACTS.sub(lambda m: m.group(1) or m.group(2) or "", current)
    current = re.sub(r"[ \t]{2,}", " ", current)
    current = re.sub(r"\n{3,}", "\n\n", current).strip()
    # 删干净了：返回空串，**由调用方决定**说什么（不要在这里硬塞一句）
    return current, removed


def has_tic(text: str) -> bool:
    """只判断有没有（给测试和统计用）。"""
    cleaned, removed = strip_tics(text)
    return bool(removed)
