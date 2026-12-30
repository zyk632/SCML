"""线的**表头**和**状态链**：把一条线压成"它是什么 + 走到哪一步了"。

## 用户对"主题"的定义（2026-10-18 原话）

> 支线的主题也好 主线的主题也好 **都是在更新的**，因为本质上
> **主题是一种对于过去信息的压缩**，也是一种**摘要**。
> 比如我昨天给某公司发了申请书，这是最新事件点，**主题可以更新为"申请书已经投递"**。
>
> 你也可以把主题当作是个**压缩过的逻辑链**：用户 8 月份提起某公司天才少年计划 →
> 下一步用户选择发邮件尝试 → 下一步某公司回复了用户要求更详细的项目文档。
>
> **也不是所有的历史信息都要写进主题**。有的信息过于同质化，完全可以压缩成
> 一个更笼统的概念……至于练了多少题、什么类型等具体情况，
> **那些应该交给跨会话记忆来兜底，而不是会话内。你记得太多完全就是在浪费 AI 的注意力。**

## 然后用户给了数据结构建议

> 实在不行你把逻辑链用**数组**来表示 —— 你一查**表头**就立马知道
> 哦原来这是和某公司天才少年相关的记忆。**数组的每一个节点都是持续更新的状态**。
> 或者也可以用**链表**，比较好查表头，也好插入。

## 所以分成两件独立的事（这是关键设计）

| | 是什么 | 会变吗 | 存在哪 |
|---|---|---|---|
| **表头**（header） | "这条线是什么" | **不变**（稳定，供匹配用） | `thread.title` |
| **状态链**（states） | "走到哪一步了" | **只增不减** | `thread.states`（JSON 数组） |

```
thread.title   = "某公司·天才少年"                      ← 表头，永不改
thread.states  = ["某公司天才少年计划", "已发邮件", "某公司要求补充文档", "已提交文档"]
                  ↑ 表头                               ↑ 当前状态
```

**为什么表头不变**：`thread_router` 的 `title_overlap` 靠它匹配。
如果表头跟着状态变（"某公司" → "某公司·已投递"），匹配会抖。

## ⚠️ 这里是**规则版**，不是理解性摘要

| 做法 | 能做什么 | 不能做什么 |
|---|---|---|
| **规则版（本模块）** | 认状态词、拼实体，追加到链上 | **读不懂逻辑**（"他说再等等"是什么状态？） |
| 理解性摘要（待做） | 真正读懂进展 | **要调 LLM（花钱）**，每次更新都要调 |

**具体的缺陷**（不要假装没有）：
状态只能**按消息顺序**追加，所以会得到 `已发邮件 → 在准备` 这种倒序，
而真实的逻辑是"先准备再发邮件"。规则版看不出这个。

## 同质化信息怎么办（用户明确要求）

> 练了多少题、什么类型 → **交给跨会话记忆兜底，不是会话内**

**本模块的响应**：表头短（≤ 16 字）、状态词表保守（只认明确说法的几个），
**宁短勿长** —— 因为主题太长就是在浪费注意力。
"""

from __future__ import annotations

from typing import Iterable, Sequence

# 状态词表：把"做了什么/到哪一步了"粗分成几类。
#
# ⚠️ **刻意保守**：只收"明确表达已完成/已发生"的说法。
#    漏判可接受（那就不追加，链短一点），
#    误判可恶（链上写了没发生的事，会误导后续对话）。
STATUS_HINTS: dict[str, tuple[str, ...]] = {
    "已投递": ("发给", "发了", "投了", "提交", "递交", "投递"),
    "已回复": ("回复说", "回复了", "回信", "答复了", "回了"),
    "已面试": ("面试了", "面完了", "笔试了"),
    "被拒": ("拒了", "拒绝", "挂了", "凉了", "没通过", "没过"),
    "通过": ("通过了", "过了", "录取", "拿到 offer", "拿到offer"),
    "在准备": ("在准备", "准备中", "复习", "在学", "刷题"),
    "已报名": ("报名了", "报了", "申请了"),
}

# ---------------------------------------------------------------- 完成态动作
#
# 见第 55.3 ③ 的实测：24 条模拟消息，状态链**只追加了 1 个**；
# 拿 10 句"明显有进展"的真实句子测，**命中 0/10**。
#
# 根因：`STATUS_HINTS` 只有 7 类，而真实对话的进展表达远比这丰富。
# 固定类别的召回率**注定很低**。
#
# 新思路：**不枚举类别**，检测"动词 + 完成标记"，把那个短语直接进链
# （"补完了"、"摆好了"）。不用穷举类别，只要认"动词"和"完成标记"。
STATE_VERBS: tuple[str, ...] = (
    "提交", "发给", "发", "投", "交", "写", "弄", "做", "跑", "看", "翻", "问", "报修",
    "报", "回", "改", "补", "试", "找", "摆", "整", "查", "买", "退", "借", "还", "洗",
    "收", "装", "修", "背", "刷", "打", "开", "关",
    # ★ 补充（2026-10-19，AI 用户跑出来才发现的缺口）：
    #   "拆完了""拍好了""念了一遍" 这些日常动作原来一个都提不出来。
    "拆", "拍", "念", "填", "打印", "寄", "发完", "传",
)

# 完成态标记（**按长度降序**：先匹配 "完了"，再匹配 "了"）
STATE_MARKS: tuple[str, ...] = ("完了", "好了", "到了", "成了", "了")

# 弱搭配：含这些的"了"**不算完成**
#
#   "翻了一下" 只是动作，不是结果
#   "了解"     不是完成标记
#   "为了/除了/算了/罢了" 是虚词
WEAK_MARKS: tuple[str, ...] = ("了一下", "了解", "为了", "除了", "算了", "罢了")

# ★ 否定词：动词前面紧邻这些 → **不算完成**。
#
# ⚠️ 这是 AI 用户跑出来的真实误判：
#     "算了不发了"   → 原来被判成 "已投递"（"发了" 命中固定类别）
#     "还没找到"     → 侥幸没命中（因为没有"了"），但那是运气，不是规则
#
# 修法：命中位置**往前 2 字**内有否定词就跳过。
# 为什么是 2 字："不发" / "没发" / "别发" / "未发" 都够；再远就不是修饰这个动词了。
NEGATORS: tuple[str, ...] = ("不", "没", "别", "未", "甭", "勿")

# 提取短语的最大长度（超过更像半句话，不要）
MAX_STATE_LEN = 8

# 表头的最大长度（**宁短勿长** —— 见模块文档"同质化信息"那节）
MAX_HEADER_LEN = 16

# 表头最多用几个实体拼
MAX_HEADER_ENTITIES = 2

# 实体名超过这个长度就不要（它更可能是半句话，不是名字）
MAX_ENTITY_LEN = 8

# 表头来源：决定它能不能参与 	itle_overlap 匹配
SOURCE_ENTITY = "entity"        # 实体拼接（可参与匹配）
SOURCE_TRUNCATED = "truncated"  # 消息截断（只用于展示）


# 疑问句的标记：这些出现就**不当成"已发生"**。
#
# ⚠️ 这条是被真实场景逼出来的：
#    "申请书发了没有？" 含"发了" → 会被判成"已投递" → **往状态链里写一件没发生的事**。
#    状态链写错了比不写更糟（后面的对话会基于错的状态推理）。
_QUESTION_MARKERS = ("吗", "呢", "？", "?", "有没有", "是否", "怎么样", "如何")


def looks_like_question(text: str) -> bool:
    """粗判疑问句（够了 —— 我们只需要"别把问句当既成事实"）。"""
    cleaned = (text or "").strip()
    if not cleaned:
        return False
    if cleaned[-1:] in {"吗", "呢", "？", "?"}:
        return True
    return any(marker in cleaned for marker in _QUESTION_MARKERS)


def detect_status(texts: Sequence[str]) -> str:
    """从**最新的往前**扫，返回第一个命中的状态；都没有就空串。

    两条规则：
    1. **从新往旧扫** —— 链要表达"现在到哪一步了"，最新的覆盖旧的。
    2. **疑问句跳过** —— "发了没有？"不是"已发"。
    """
    for text in reversed(texts):
        if looks_like_question(text):
            continue
        for label, hints in STATUS_HINTS.items():
            for hint in hints:
                pos = text.find(hint)
                if pos < 0:
                    continue
                # ★ 否定句不算完成："不发了" / "没发了" / "别发了"
                if any(neg in text[max(0, pos - 2): pos] for neg in NEGATORS):
                    continue
                return label
    return ""


def detect_action_state(text: str) -> str:
    """检测"动词 + 完成标记"，返回那个短语（"补完了" / "摆好了"）。

    ## 保守原则：宁可漏，不要错

    状态链**写错了比空着更糟**（后面的对话会基于错的状态推理）。所以：

    - **动词必须在词表里**（不猜"什么词像动词"）
    - **排除弱搭配**（"翻了一下"只是动作，不是结果；"了解"不是完成）
    - **短语太长就放弃**（> 8 字更像半句话）
    - 提取不出来 → 返回空串，**不追加**

    **永不抛异常**。
    """
    cleaned = text or ""
    if not cleaned:
        return ""
    for mark in STATE_MARKS:                    # 先长后短（"完了" 优先于 "了"）
        start = 0
        while True:
            idx = cleaned.find(mark, start)
            if idx < 0:
                break
            start = idx + 1
            window = cleaned[max(0, idx - 6): idx + len(mark) + 2]
            if any(weak in window for weak in WEAK_MARKS):
                continue
            # 往前找最近的动词（离完成标记 6 字以内）
            best = -1
            for verb in STATE_VERBS:
                pos = cleaned.rfind(verb, max(0, idx - 6), idx)
                if pos > best:
                    best = pos
            if best < 0:
                continue
            # ★ 否定词紧邻动词 → 不算完成（"不发了" 不是 "已发"）
            if any(neg in cleaned[max(0, best - 2): best] for neg in NEGATORS):
                continue
            phrase = cleaned[best: idx + len(mark)]
            if 2 <= len(phrase) <= MAX_STATE_LEN:
                # ⚠️ 动词和完成标记之间**不能有空格/标点**。
                #
                # 不加这条会提取出 "找到一只 绝了" 这种：
                # "找" 在"找到一只"里、"了" 在"绝了"里，中间隔着空格 —— 不是一件事。
                # 实测："耳塞我翻了一下 只找到一只 绝了" 会被错误提取成 "找到一只 绝了"。
                if not any(sep in phrase for sep in (" ", "，", "。", "、", "！", "？")):
                    return phrase
    return ""


def detect_state(text: str) -> str:
    """**总入口**：先试固定类别（高精度），再试完成态动作（宽覆盖）。

    为什么这个顺序：固定类别是"**确知的状态**"（"已投递"），
    完成态动作是"**知道做了但不知道怎么归类**"（"补完了"）。前者更准，优先。
    """
    label = detect_status([text])
    if label:
        return label
    return detect_action_state(text)


def make_header(
    text: str,
    entities: Iterable[str] = (),
    *,
    max_len: int = MAX_HEADER_LEN,
) -> str:
    """生成**表头**（这条线是什么）。**不含状态** —— 状态在 `states` 里。

    优先用实体拼（"某公司·天才少年"），因为实体是稳定、短、可匹配的；
    实在没有实体才退回"消息开头几个字"。

    **永不抛异常**（空输入返回空串）。
    """
    picked: list[str] = []
    for raw in entities or ():
        name = str(raw).strip()
        if not name or name in picked:
            continue
        if len(name) > MAX_ENTITY_LEN:
            continue
        picked.append(name)
        if len(picked) >= MAX_HEADER_ENTITIES:
            break

    if picked:
        return "·".join(picked)[:max_len]

    latest = (text or "").replace("\n", " ").strip()
    return latest[:max_len]


def make_header_with_source(
    text: str,
    entities: Iterable[str] = (),
    *,
    max_len: int = MAX_HEADER_LEN,
) -> tuple[str, str]:
    """生成表头 **并标出它的来源**。

    ## 为什么需要这个（真实使用逼出来的）

    make_header 有两种产出，**质量差得很远**：

        "某公司·天才少年"    ← 实体拼接，**短、稳定、能用来匹配**
        "在吗 今天概率论小测直接给我干懵"  ← 消息截断，**什么词都有**

    而 	hread_router 的 	itle_overlap 用最长公共子串匹配表头。
    截断表头里全是直接回去我今这种普通词 —— 于是**任意一句话都能和
    好几条线重合**，判断直接退化成 clarify。

    **实测**（experiments/simulated_user_run.py，24 条）：澄清率 **21%**，
    其中 4/5 是 	itle_overlap 命中在直接回去那我先上。

    所以：**只有 entity 来源的表头才允许参与重合匹配**，
    	runcated 的只当展示用。
    """
    header = make_header(text, entities, max_len=max_len)
    picked = [
        str(e).strip() for e in (entities or ())
        if str(e).strip() and len(str(e).strip()) <= MAX_ENTITY_LEN
    ]
    source = SOURCE_ENTITY if picked and header == "·".join(
        picked[:MAX_HEADER_ENTITIES])[:max_len] else SOURCE_TRUNCATED
    return header, source
