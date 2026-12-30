"""人格漂移护栏：判断一张经验卡是不是"在写助手自己的说话方式"（2026-10-27）。

## 为什么需要

实测本人库：76 张 L2 卡里有 8 张是"助手被调侃就自嘲接梗""助手根据反馈调整语气"
这类**风格卡**。它们每次被检索出来，就等于告诉模型"你一贯如此"——
人格因此越聊越固化，改 `personas/*.md` 也压不住（那是文件，卡是数据）。

## 两道防线

1. **写卡时**：提示词里明令"只提炼用户侧的经验"（见 `card_extractor.SYSTEM_PROMPT`）；
2. **写卡后**：用本模块做一次**确定性校验**，命中就打 `meta.assistant_style = 1`，
   检索时按 `RETRIEVAL_STYLE_CARD_WEIGHT` 降权。

提示词管不住模型（实测总会漏几条），所以在数据上再兜一层 ——
这比"相信模型会听话"可靠。
"""

from __future__ import annotations

import re

# 主语是"助手/机器人" + 风格类动词/名词 → 这是一张风格卡
_STYLE_WORDS = (
    "自嘲", "接梗", "撒娇", "语气", "口头禅", "说话方式", "说话风格",
    "人设", "回答方式", "口吻", "卖萌", "阴阳", "怼",
)
_SUBJECT = re.compile(r"(助手|机器人|它自己|这类模型|模型自己)")
_WINDOW = 16

# 卡片正文里出现第一人称自我设定（"我这条鱼""我是条鱼""我们鱼"）也算
_FIRST_PERSON_SELF = re.compile(r"(我这条?鱼|我是条?鱼|我们鱼|这只肥鱼|胖鱼我)")


def looks_like_assistant_style(text: str) -> bool:
    """这张卡是不是在描述**助手自己的风格/人设**。

    规则刻意保守（宁可漏，不可错杀用户侧的经验卡）：
    - 只看"助手/机器人"附近 16 字内有没有风格词；
    - 外加第一人称自我设定；
    - 用户自己的语气/口头禅**不**算（那是关于用户的事实，该保留）。
    """
    raw = str(text or "")
    if not raw.strip():
        return False
    if _FIRST_PERSON_SELF.search(raw):
        return True
    for match in _SUBJECT.finditer(raw):
        window = raw[match.start(): match.start() + len(match.group(0)) + _WINDOW]
        if any(word in window for word in _STYLE_WORDS):
            return True
    return False


def flag_meta(meta: dict | None, text: str) -> dict:
    """给卡的 meta 打标记（不改原字典）。"""
    out = dict(meta or {})
    if looks_like_assistant_style(text):
        out["assistant_style"] = True
    return out

def mostly_from_assistant(source_types: list[str], *, ratio: float = 0.5) -> bool:
    """卡片来源里**一半以上是助手自己的话** → 大概率是"助手怎么应对"的卡。

    为什么要这一条：光看文字判不出来。实测那 3 张"顺势而为"卡的正文是
    "被人拿体型开玩笑…顺着玩笑把称呼接过来"，**一个"助手"都没写**，
    但它的 `source_refs` 全指向助手自己说过的话 —— 这种只能靠来源判定。
    """
    kinds = [str(kind or "") for kind in source_types]
    if not kinds:
        return False
    assistant = sum(1 for kind in kinds if kind in {"assistant_msg", "assistant"})
    return assistant / len(kinds) > float(ratio)

def has_style_vocab(text: str) -> bool:
    """正文里有没有"说话方式"的词（自嘲/接梗/语气/口头禅…）。

    单独抽出来，是因为"按来源判定"必须**再加这一步**：否则会把
    "助手给的作息建议"（来源是助手的话，但内容是用户侧的事实）误判成风格卡 ——
    2026-11-01 在朋友那个会话库上实测到 4 条这种误报。
    """
    raw = str(text or "")
    return any(word in raw for word in _STYLE_WORDS)


def should_flag_card(domain: str, text: str, source_types: list[str]) -> bool:
    """一张 L2 卡要不要打 `assistant_style` 标记（**唯一的判定入口**）。

    三条规则（按顺序）：
    1. **L1 统计卡永远不打**：它是"现象统计"，不是经验，而且常规检索本来就不返回它；
    2. 正文里在写"助手自己的风格/人设" → 打；
    3. 来源一半以上是助手自己的话 → 打（正文可能一个"助手"都没写，见 `mostly_from_assistant`）。
    """
    if str(domain or "") == "l1_stat":
        return False
    if looks_like_assistant_style(text):
        return True
    # 只靠来源不够：还要正文里确实有"说话方式"的词。
    return mostly_from_assistant(source_types) and has_style_vocab(text)
