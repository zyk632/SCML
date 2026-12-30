"""这一句到底需不需要去翻长期记忆？（2026-10-23 主线）

## 为什么要有它

审计（`设计与检索审计_2026-10-20.md`）的主结论：

> 先让系统"**只在该记忆时记忆，只在该检索时检索**"，再谈权重。

现在 `Nodes.retrieve` 对每句话都跑一次分层检索：
- "在吗" 也要算 embedding、查 L2、可能再下钻 L0；
- "帮我写个排序" 这种自足问题，检索结果基本是噪音；
- 省下的不只是钱，还有**上下文被无关记忆污染**的风险。

## 保守策略

**只跳过"明显不需要"的句子**：

- 招呼/应答/短寒暄（"在吗""嗯""哈哈""今天好累"）；
- 自足的知识/代码/翻译请求（"C 语言指针怎么理解""帮我写个排序"）；
- 没有记忆线索的短句。

**拿不准就默认检索**。原因：漏检的代价（答不出"你上次说的"）
比多检一次（一点延迟/钱）大得多——尤其是用户对"你忘了"极其敏感。

## 不做的事

- 不在这里判断"该不该写入 L0"：L0 是原始日志，应该全记；
  过滤发生在巩固阶段（低价值归档）。
- 不调 LLM：纯规则，零延迟、零成本、可单测。
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class QueryRoute:
    """路由结果：要不要检索长期记忆，以及为什么。"""

    needs_memory: bool
    kind: str
    reason: str


# 明确指向"过去/记忆"的词。命中就一定要检索。
_MEMORY_CUES: tuple[str, ...] = (
    "记得", "记不记得", "还记得", "忘了", "忘没忘",
    "上次", "上回", "之前", "以前", "刚才", "刚刚",
    "那天", "当时", "那次", "那件事", "那个事",
    "我说过", "我提过", "我讲过", "你答应", "你说过",
    "我们说好", "你之前", "你上次", "后来", "结果呢",
)

# 个人事实/持续状态：检索一下通常有用（可能之前聊过）。
_PERSONAL_CUES: tuple[str, ...] = (
    "我最近", "我这", "我在", "我的", "我喜欢", "我讨厌", "我习惯",
    "我住", "我学", "我专业", "我叫", "我室友", "我朋友", "我家人",
    "我工作", "我对象", "我男", "我女", "我考研", "我面试",
    "我妈妈", "我爸爸", "我家里", "我身体", "我睡眠",
    "我数学", "我英语", "我语文", "我专业课", "我成绩", "我分数",
    "我复习", "我备考", "我考试", "我决定",
    "去面试", "要面试", "面试了", "怎么选", "该选",
)

# 完全自足的知识/操作请求：不需要长期记忆（除非同时有记忆线索）。
_STANDALONE_PREFIXES: tuple[str, ...] = (
    "帮我写", "帮我翻译", "帮我算", "帮我查", "解释一下", "解释下",
    "什么是", "怎么", "为什么", "如何", "写一个", "写个", "计算",
    "求一个", "介绍一下", "推荐一下", "翻译一下",
)

_STANDALONE_WORDS: tuple[str, ...] = (
    "代码", "报错", "函数", "算法", "数学", "公式", "翻译", "语法",
    "指针", "数组", "数据库", "接口", "排序", "时间复杂度",
)

# ★ "任务领域词" ≠ "自足"（审计 P1-1，2026-10-26 修）。
#
# 旧逻辑只看到"代码/数学"这类词就判成自足问题、**完全不检索**，
# 于是这三句被误判（实测）：
#     "这个代码继续"     → 不检索   ✗   "这个"明确指向前面那段
#     "数学复习计划呢"   → 不检索   ✗   "计划"是他自己的长期安排
#     "帮我按上次那个格式写" → 检索 ✓  （反而对了，因为"上次"是记忆线索）
#
# 真正的判据是**有没有依赖上文**，不是"这句属于哪个领域"。
# 所以：命中这类承接/指代词时，只把结论从"不检索"降级为"用上下文，不翻长期记忆"，
# 而不是直接判自足 —— 这样压缩页和最近原文还在，不会答得像失忆。
_CONTEXT_CUES: tuple[str, ...] = (
    "这个", "那个", "这些", "那些", "这条", "那条", "这份", "那份",
    "它", "接着", "继续", "然后", "上面", "前面", "刚才", "再说",
    "还有呢", "不是这个",
)


def _context_dependent(text: str) -> bool:
    """这句话是不是**依赖上文**（指代/承接），而不是自足的问题。

    "呢" 结尾的短问句算承接：中文里"……呢"几乎总是"接着上面问"。
    实测用例："数学复习计划呢"（含领域词"数学"，但明显是在追问自己的计划）。
    """
    if any(cue in text for cue in _CONTEXT_CUES):
        return True
    return text.endswith("呢") and len(text) <= 12

# 招呼/应答/极短寒暄：整句匹配才算，避免"好"出现在正文里误伤。
_SMALLTALK_RE = re.compile(
    r"^(在吗|在不在|在|你好|您好|hi|hello|哈喽|嗨|早|早安|早上好|"
    r"晚安|晚上好|哈|哈哈|哈哈哈|嗯|哦|噢|行|好|可以|收到|ok|"
    r"谢谢|谢了|没事|算了|睡了|困了|吃了吗|在干嘛|干啥呢)"
    r"[。！？!?~～\s]*$",
    re.IGNORECASE,
)


def route_query(text: str) -> QueryRoute:
    """纯规则路由。拿不准 → 默认检索（保守）。"""
    raw = (text or "").strip()
    if not raw:
        return QueryRoute(False, "no_memory", "空输入")

    # 1. 明确记忆线索优先：哪怕句子里有"怎么"也要检索。
    for cue in _MEMORY_CUES:
        if cue in raw:
            return QueryRoute(True, "memory", f"记忆线索：{cue}")

    # 2. 个人事实/持续状态：检索通常有用。
    for cue in _PERSONAL_CUES:
        if cue in raw:
            return QueryRoute(True, "memory", f"个人线索：{cue}")

    # 3. 招呼/应答/短寒暄：不需要长期记忆。
    if _SMALLTALK_RE.match(raw):
        return QueryRoute(False, "no_memory", "招呼/应答")

    # 4. 自足的知识/操作请求：不需要长期记忆。
    #
    #    ⚠️ 但"含领域词"不等于"自足"（P1-1）：句子里有指代/承接时，
    #    它依赖的是**上文**，该保留上下文（压缩页 + 最近原文），只是不翻长期记忆。
    for prefix in _STANDALONE_PREFIXES:
        if raw.startswith(prefix):
            if _context_dependent(raw):
                return QueryRoute(False, "local_context", f"依赖上文：{prefix}")
            return QueryRoute(False, "no_memory", f"自足请求：{prefix}")
    for word in _STANDALONE_WORDS:
        if word in raw:
            if _context_dependent(raw):
                return QueryRoute(False, "local_context", f"含「{word}」但依赖上文")
            return QueryRoute(False, "no_memory", f"自足问题：{word}")

    # 5. 极短、没有线索的句子：先当寒暄，不翻长期记忆。
    #    最近几轮历史仍会进 prompt（respond 里带 history[-6:]）。
    if len(raw) <= 8:
        return QueryRoute(False, "local_context", "无线索短句")

    # 6. 拿不准：检索。漏检比多检更糟。
    return QueryRoute(True, "memory", "默认保守检索")


def context_plan(text: str) -> dict[str, bool | str]:
    """审计 P0-3：不要只用一个 `needs_memory` 决定所有历史渠道。

    返回各渠道是否注入：
      local_history   最近原文（始终可用）
      compressed_page 本会话旧压缩页（自足问题不该带）
      semantic_memory L0/L2 向量检索
      timeline        跨会话时间线（仅连续性问句）
    """
    route = route_query(text)
    return {
        "route": route.kind,
        "reason": route.reason,
        "local_history": True,
        # 自足问题（寒暄/写代码）不带旧压缩页；local_context 仍带。
        "compressed_page": route.kind != "no_memory",
        "semantic_memory": route.needs_memory,
        "timeline": False,      # 由 timeline.is_continuity_query 单独决定
    }
