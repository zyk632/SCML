"""话题归属判断：这条消息该归到哪条线？（**纯规则，不调模型、不算嵌入**）

## 它解决什么问题

用户 2026-10-17 的问题：

> 隔了段时间重启聊天的，要么是新话题，要么就是老话题重提。
> **难道只能做余弦检索来检测吗？我目前想到的方案只有这个。**

**答案：不只能靠余弦，而且余弦应该排最后。**
能用词面/结构判断的，就不要用语义相似度 ——
这是本项目一贯的原则（"别名表给模型"那次是同一个道理）。

## 四类信号（按优先级）

```
① 显式指代  "上次/之前/你记得/继续刚才"
② 实体命中  "某公司" 出现在某条线的实体表里
③ 转折词    "对了/另外/顺便"      → 判新话题
④ 逻辑粘连  "对/不是/那/所以" 开头 → 判延续
⑤ 余弦兜底  （本模块**不做** —— 它需要嵌入，留给调用方）
```

**⚠️ 这里的顺序不是随便排的**：
- ①② 判"老话题重提"，③ 判"新话题"，④ 判"延续"
- ③ 必须排在 ④ 前面，因为"**对了**"开头也含"对"，会被 ④ 误判成延续

## ⚠️ 一个关键的设计约束（用户当场纠正过我）

**能缓存的只有实体，不是指代。**

```
❌ 错：用户答"某公司那个" → 记住 "那个计划" → 某公司线
   （"那个计划"是纯指代，下次语境变了就错判，而且错得很难发现）

✅ 对：用户答"某公司那个" → ① 本次归属到某公司线（一次性）
                        ② 若"某公司"是表里没有的新实体，才加进去
```

所以本模块**不做任何缓存** —— 它只回答"这一次归哪条线"。
缓存的职责在别处，且**只缓存实体**。

## 判不出来时怎么办

| 有指代 | 有实体 | 动作 | 理由 |
|---|---|---|---|
| ✅ | ✅ | `reuse` | 用户提旧事，实体指明了是哪条 |
| ✅ | ❌ | **`clarify`** | **用户明确在提旧事，但定位不了 → 必须问** |
| ❌ | ✅ | `reuse` | 实体直接指明 |
| ❌ | ❌ | `new` | 默认新话题，**不打扰用户** |

**只有"用户明确提旧事却定位不了"才问** —— 这是最少的打扰。
其余情况走默认（宁可多开一条线，也不误归旧线、也不乱问）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Sequence

# ---------------------------------------------------------------- 动作

ACTION_REUSE = "reuse"        # 归到已有线
ACTION_NEW = "new"            # 开新线
ACTION_CLARIFY = "clarify"    # 判不出来，问用户

# ---------------------------------------------------------------- 信号

SIGNAL_REFERENT = "referent"      # 显式指代
SIGNAL_ENTITY = "entity"          # 实体命中
SIGNAL_TITLE = "title_overlap"    # 和线标题的字面重合（弱信号，见 STOPWORDS 那节）
SIGNAL_TRANSITION = "transition"  # 转折词（新话题）
SIGNAL_COHESION = "cohesion"      # 逻辑粘连（延续）
SIGNAL_CONTINUITY = "continuity"  # ★ 对话流连续（"顺着讲"，见下）
SIGNAL_DEFAULT = "default"        # 都没有 → 默认新话题

# ★ 连续性阈值：距上一条消息多久之内，算"还在同一个对话流里"。
#
# ⚠️ 这个信号是**被真实场景逼出来的**（不是想当然加的）：
#
#   我原来的规则是"什么信号都没有 → 默认开新线"（保守）。
#   但端到端跑出来，正常对话被拆成一堆线：
#
#       1. 我打算申请某公司的天才少年计划   → new（建线 A）
#       2. 我刚把申请书发给某公司了        → reuse A（靠"申请书"重合）
#       3. 某公司回复说让我补充项目文档     → reuse A（靠"某公司"重合）
#       4. **我把项目文档提交了**         → **new**（另开一条线！）
#
#   第 4 条明明在顺着讲，只是**没重复实体**。用户的原话：
#   > "我自己聊天的时候是会顺着逻辑关系讲下去的，像这样的肯定一条逻辑线贯穿下去"
#
#   所以加这一条：**距上一条很近、又没有转折词/指代 → 算顺着讲，归当前主线**。
#
#   为什么仍然保守：③ 转折词排在它前面（"对了/另外"照样开新线），
#   ① 指代也排在它前面（"上次那个"照样去定位），所以不会把真换话题的误归。
CONTINUITY_GAP_S: float = 300.0   # 5 分钟

# ---------------------------------------------------------------- 词表
#
# ⚠️ 词表刻意**保守**：只收明确的说法。
#    宁可漏判（走到 default → 开新线，损失小），也不要误判
#    （把新话题归进旧线 → 污染旧线语义，而且很难发现）。

# ★ 指代要分两类 —— 这是我自己第一版写漏的地方：
#
#   REFERENT_PAST    "上次/上回/之前"  → 指的是**过去某条线**，需要定位（可能要问）
#   REFERENT_RECENT  "刚才/继续/接着"  → 指的是**紧接当前这条线**，直接归 active
#
#   如果混成一类，那"继续刚才说的"会被当成"要去找旧线" → 误判成 clarify。
REFERENT_PAST: tuple[str, ...] = (
    "上次", "上回", "之前", "先前", "早先", "上个月", "上周", "昨天", "前两天",
    "你记得", "还记得", "记不记得", "是否记得",
    "我跟你", "我跟你说过", "我提过", "我说过", "提过的",
    # ★ 弱指代：这些**明确指过去**，但不是"上次"这种强词。
    #
    # ⚠️ 加这一组的直接原因：泛化测试里 "那件事你还有印象吗" 被判成了"承接当前线"，
    #    因为粘连判据只看开头是"那"。
    #    但 "那" 有两种用法 ——
    #        "**那**你说该怎么办"     → 承接（延续当前）
    #        "**那件事**你还有印象吗"  → 指代（在提旧事，该问用户）
    #    所以把"明确指过去"的组合收进来，让它在 ① 就被识别，不会被 ④ 误判。
    "那件事", "那次", "那回", "那时候", "那阵子", "那个事",
    "有印象", "还记得吗", "记得吗",
)

REFERENT_RECENT: tuple[str, ...] = (
    "刚才", "前面", "继续刚才", "接着刚才", "回到刚才",
    "接着说", "接着上次", "说回刚才", "继续", "接着说下去",
)

TRANSITION_HINTS: tuple[str, ...] = (
    "对了", "另外", "顺便", "换个话题", "换一个话题",
    "说个事", "还有个事", "另外问", "顺便问",
    "再问一个", "还有个问题", "聊别的", "说点别的",
)

# ④ 只看**开头**，且必须排在 ③ 之后判（"对了" 也以"对"开头）
COHESION_HINTS: tuple[str, ...] = (
    "对", "不是", "那", "所以", "而且", "但是", "不过",
    "我补充", "补充一下", "也就是说", "然后", "还有",
)

# ---------------------------------------------------------------- 标题重叠用的停用词
#
# ★ 为什么需要这一组（这是**接线时发现的真缺陷**，不是想当然加的）：
#
#   第一条消息"某公司那边有消息了"会建一条线，但**线里没有实体**
#   （中文无引号，`entity_extractor` 抽不出"某公司"）。
#   于是第三条"我上次说的某公司那个事"→ 有指代、无实体 → clarify → **归不回去**。
#   **第一条消息建的线永远废掉** —— 整个功能等于白做。
#   （`verify_im_adapter.py` 的"消息归回了某公司线"那条断言抓到了它。）
#
#   补救：让 `thread_router` 也看**和线标题的字面重合**。
#   但字面重合噪声很大（"我不知道"和"你知道"共"知道"），
#   所以必须配一张停用词表 —— 常见词重合**不算**线索。
#
# ⚠️ 这张表是权宜之计。终极方案是**把实体抽对**（第 44.6）。
STOPWORDS: frozenset[str] = frozenset({
    "什么", "怎么", "为什", "这个", "那个", "这些", "那些", "我们", "你们", "他们",
    "知道", "觉得", "应该", "可以", "还是", "就是", "但是", "不过", "因为", "所以",
    "如果", "现在", "今天", "明天", "昨天", "时候", "问题", "事情", "东西", "内容",
    "计划", "一下", "没有", "已经", "不是", "一个", "一些", "这样", "那样", "这里",
    "那里", "自己", "别人", "有点", "比较", "非常", "真的", "确实", "其实", "然后",
    "还有", "另外", "顺便", "对了", "上次", "之前", "刚才", "记得", "印象", "消息",
    "方面", "情况", "地方", "时间", "办法", "想要", "需要", "可能", "不会", "起来",
})

# 标题重叠要求的最短公共子串长度。
#
# 为什么是 2：中文两字词占多数专有名词（"某公司"、"某学校"、"托福"）。
# 为什么不能再短：单字重合（"的"、"了"）毫无信息量。
_MIN_OVERLAP_LEN = 2


def _longest_common_substring(a: str, b: str) -> str:
    """最长公共**连续**子串（短文本用 O(n*m) 的 DP 足够快）。

    用连续子串而不是"共同词集合"：中文没有空格，
    分词器未必能切出"某公司"（它不是词表里的词）。
    """
    if not a or not b:
        return ""
    la, lb = len(a), len(b)
    dp = [0] * (lb + 1)
    best_len = 0
    best_end = 0
    for i in range(1, la + 1):
        prev = 0
        for j in range(1, lb + 1):
            if a[i - 1] == b[j - 1]:
                cur = prev + 1
                if cur > best_len:
                    best_len = cur
                    best_end = i
                dp[j], prev = cur, dp[j]
            else:
                dp[j], prev = 0, dp[j]
    return a[best_end - best_len: best_end] if best_len else ""


def _title_overlap(text: str, threads: Sequence[Thread]) -> list[tuple[str, str]]:
    """这条消息和各条线的**标题**的重合（已过滤停用词和标点）。

    ⚠️ 两道过滤都是被真实误匹配逼出来的：

    1. **停用词** —— 没有它，"我不知道"和"你知道"会因"知道"匹配上。
    2. **必须全是字/字母/数字** —— 没有它，"对了,考试的事"和
       "…消息了,让我等通知"会因为公共子串 **`"了,"`** 匹配上
       （长度 2 达标、也不在停用词里），于是**把新话题硬塞进旧线**。
       这条是 `verify_im_adapter.py` 的"第二条消息开了新线"抓到的。
    """
    hits: list[tuple[str, str]] = []
    for thread in threads:
        if not thread.title:
            continue
        # ★ 只匹配**实体拼接**的表头。
        #
        # 截断表头（"在吗 今天某门课小测直接给我干懵"）里全是普通词，
        # 任意一句话都能和它"重合" → 多条线命中 → 退化成 clarify。
        # 实测把所有线的澄清率推到了 21%（4/5 是这个原因）。
        if str(getattr(thread, "title_source", "entity")) != "entity":
            continue
        common = _longest_common_substring(text, _norm(thread.title))
        if len(common) < _MIN_OVERLAP_LEN:
            continue
        if not all(ch.isalnum() for ch in common):
            continue          # 含标点/符号 → 不是"字面重合"，是巧合
        if common in STOPWORDS:
            continue
        hits.append((thread.thread_id, common))
    return hits


@dataclass(frozen=True)
class Thread:
    """一条线（话题 / 实体 / 项目）。

    `entities` 是这条线里**出现过的稳定实体**（专有名词、项目名、人名）。
    ⚠️ 由调用方提供 —— 本模块不做实体抽取（那是另一个问题）。
    """

    thread_id: str
    title: str = ""
    entities: frozenset[str] = field(default_factory=frozenset)
    # 表头来源：只有 `entity` 的才参与 `title_overlap` 匹配。
    #
    # ⚠️ 默认给 `entity` 是**刻意的乐观**：现有测试和调用方构造 `Thread(...)`
    #    时不用改。生产路径（`message_model`）会显式传真实来源。
    title_source: str = "entity"


@dataclass(frozen=True)
class RouteDecision:
    """判断结果。**带 `why`**，因为"为什么这么分"必须能解释。"""

    action: str
    thread_id: str | None = None
    signal: str = ""
    why: str = ""
    candidates: tuple[str, ...] = ()          # clarify 时给用户的选项
    matched: tuple[str, ...] = ()             # 命中了哪些词/实体（可审计）

    def __str__(self) -> str:
        base = f"{self.action}"
        if self.thread_id:
            base += f"({self.thread_id})"
        return f"{base} [{self.signal}] {self.why}"


def _norm(text: str) -> str:
    """规范化：去空白、全角转半角标点，便于词面匹配。"""
    text = (text or "").strip()
    text = text.replace("，", ",").replace("。", ".").replace("？", "?")
    text = text.replace("！", "!").replace("；", ";").replace("：", ":")
    return re.sub(r"\s+", "", text)


def _hit_words(text: str, words: Sequence[str]) -> list[str]:
    return [w for w in words if w in text]


def _hit_entities(text: str, threads: Sequence[Thread]) -> dict[str, list[str]]:
    """每条线命中了哪些实体（实体区分大小写，中文一般无所谓）。"""
    hits: dict[str, list[str]] = {}
    for thread in threads:
        matched = [e for e in thread.entities if e and e in text]
        if matched:
            hits[thread.thread_id] = matched
    return hits


def _pick_best(hits: dict[str, list[str]]) -> tuple[str | None, list[str]]:
    """命中最多的那条；并列则返回 None（= 判不出来，交给 clarify）。"""
    if not hits:
        return None, []
    best = max(len(v) for v in hits.values())
    winners = [k for k, v in hits.items() if len(v) == best]
    if len(winners) > 1:
        return None, sorted({e for v in hits.values() for e in v})
    return winners[0], hits[winners[0]]


def route(
    text: str,
    *,
    threads: Sequence[Thread] = (),
    active_thread_id: str | None = None,
    gap_seconds: float | None = None,
) -> RouteDecision:
    """判断这条消息归哪条线。

    参数：
        text              用户这一轮的话（聚合后也可以）
        threads           已有线的列表（每个带实体表）
        active_thread_id  当前主线（圆心）
        gap_seconds       **距上一条消息过了多少秒**。
                          传了它才启用"连续性"判断（④'）：
                          距上一条 ≤ `CONTINUITY_GAP_S` 且无转折词 → 算"顺着讲"。
                          `None` = 不知道（比如重启后第一条），就不启用。

    返回 `RouteDecision`，**不会抛异常**（输入空文本返回 `new`）。
    """
    raw = text or ""
    norm = _norm(raw)
    if not norm:
        return RouteDecision(ACTION_NEW, signal=SIGNAL_DEFAULT,
                             why="空文本，按新话题处理")

    referents_past = _hit_words(norm, REFERENT_PAST)
    referents_recent = _hit_words(norm, REFERENT_RECENT)
    transitions = _hit_words(norm, TRANSITION_HINTS)
    entities = _hit_entities(norm, threads)

    # ---- ⓪ "刚才/继续/接着" → 紧接当前，直接归 active（不需要定位过去）
    if referents_recent and active_thread_id:
        return RouteDecision(
            ACTION_REUSE, active_thread_id, SIGNAL_REFERENT,
            f"有「{referents_recent[0]}」，指紧接当前这条线 → 归当前主线",
            matched=tuple(referents_recent),
        )

    # ---- ① 有"过去"指代：用户在提旧事
    if referents_past:
        thread_id, matched = _pick_best(entities)
        if thread_id:
            return RouteDecision(
                ACTION_REUSE, thread_id, SIGNAL_REFERENT,
                f"有指代「{referents_past[0]}」，且实体「{'、'.join(matched)}」指明是哪条线",
                matched=tuple(referents_past) + tuple(matched),
            )
        # 没有实体 → **先试标题重叠**（弱信号，但比"直接问用户"好）
        overlaps = _title_overlap(norm, threads)
        if len(overlaps) == 1:
            return RouteDecision(
                ACTION_REUSE, overlaps[0][0], SIGNAL_TITLE,
                f"有指代「{referents_past[0]}」，且和那条线的标题都含「{overlaps[0][1]}」",
                matched=tuple(referents_past) + (overlaps[0][1],),
            )
        if len(overlaps) > 1:
            return RouteDecision(
                ACTION_CLARIFY, None, SIGNAL_TITLE,
                f"有指代「{referents_past[0]}」，但和**多条线**的标题都重合"
                f"（{'、'.join(o[1] for o in overlaps)}）→ 分不出是哪条",
                candidates=tuple(o[0] for o in overlaps),
                matched=tuple(referents_past),
            )
        # 还是不行 → 用户明确提旧事，我定位不了 → **必须问**
        options = tuple(t.thread_id for t in threads)
        return RouteDecision(
            ACTION_CLARIFY, None, SIGNAL_REFERENT,
            f"有指代「{referents_past[0]}」，但没有任何实体/标题重合能定位 → 只能问用户",
            candidates=options,
            matched=tuple(referents_past),
        )

    # ---- ② 无指代但有实体命中：直接归那条线
    if entities:
        thread_id, matched = _pick_best(entities)
        if thread_id:
            return RouteDecision(
                ACTION_REUSE, thread_id, SIGNAL_ENTITY,
                f"实体「{'、'.join(matched)}」直接指明是哪条线",
                matched=tuple(matched),
            )
        # 多个线并列命中 → 判不出来
        return RouteDecision(
            ACTION_CLARIFY, None, SIGNAL_ENTITY,
            f"多个线都命中了实体（{'、'.join(matched)}），并列分不出主次",
            candidates=tuple(sorted(entities)),
            matched=tuple(matched),
        )

    # ---- ②' 无指代、无实体，但和某条线的**标题**有字面重合
    #
    # ★ 这一条是为了救"第一条消息建的线没实体"那个洞（见 STOPWORDS 那节的说明）。
    #   它比实体弱（字面重合不等于同一件事），所以：
    #     · 唯一命中 → 归它
    #     · 多条命中 → **问用户**（不赌）
    overlaps = _title_overlap(norm, threads)
    if len(overlaps) == 1:
        # ★ 2026-10-26：**软信号不单独决定**。
        #
        # 原来这里"标题字面重合"就归旧线。问题是它太软：
        # "Overall/Table/Please" 那种噪声词一旦进了标题或实体，
        # 任何沾边的消息都会被吸进旧线，而**错误合并比错误拆分贵得多**
        # （合并会污染记忆且难恢复；拆分只是多一条线，还能被回收）。
        #
        # 所以：只有字面重合、没有实体也没有指代 → 不归、也不新建，
        # 交给 clarify（消息照常落库、正常回答，只是不挂线）。
        return RouteDecision(
            ACTION_CLARIFY, None, SIGNAL_TITLE,
            f"只有标题字面重合「{overlaps[0][1]}」，没有实体/指代 → 不敢归旧线",
            candidates=(overlaps[0][0],),
            matched=(overlaps[0][1],),
        )
    if len(overlaps) > 1:
        return RouteDecision(
            ACTION_CLARIFY, None, SIGNAL_TITLE,
            f"和多条线的标题都重合（{'、'.join(o[1] for o in overlaps)}）→ 分不出是哪条",
            candidates=tuple(o[0] for o in overlaps),
            matched=tuple(o[1] for o in overlaps),
        )

    # ---- ③ 转折词：新话题（**必须排在 ④ 之前**，否则"对了"会被当成延续）
    if transitions:
        return RouteDecision(
            ACTION_NEW, None, SIGNAL_TRANSITION,
            f"有转折词「{transitions[0]}」，按新话题处理",
            matched=tuple(transitions),
        )

    # ---- ④ 逻辑粘连（只看开头）
    head = norm[:4]
    for hint in COHESION_HINTS:
        if head.startswith(hint):
            if active_thread_id:
                return RouteDecision(
                    ACTION_REUSE, active_thread_id, SIGNAL_COHESION,
                    f"以「{hint}」开头，是对上一条的承接 → 延续当前主线",
                    matched=(hint,),
                )
            # 没有主线可承接 → 当新话题
            return RouteDecision(
                ACTION_NEW, None, SIGNAL_COHESION,
                f"以「{hint}」开头，但当前没有主线 → 当新话题",
                matched=(hint,),
            )

    # ---- ④' ★ 连续性：距上一条很近、又没有转折词/指代 → 算"顺着讲"
    #
    # 这是**被自己跑出来的错误逼出来的**（见 CONTINUITY_GAP_S 的注释）：
    # "我把项目文档提交了"这种顺着讲的话，因为没重复实体，被拆成了新线。
    #
    # 为什么放在 ③ 之后：转折词（"对了/另外"）是"我要换话题"的明确信号，
    # 连续性只是"没有换话题的证据"，所以转折词优先。
    if (
        active_thread_id
        and gap_seconds is not None
        and 0 <= gap_seconds <= CONTINUITY_GAP_S
    ):
        return RouteDecision(
            ACTION_REUSE, active_thread_id, SIGNAL_CONTINUITY,
            f"距上一条 {gap_seconds:.0f} 秒（≤ {CONTINUITY_GAP_S:.0f}）"
            f"且没有转折词 → 算顺着讲，归当前主线",
        )

    # ---- ⑤ 都没有：**默认开新线**（不打扰用户）
    #
    # ⚠️ 为什么不默认"归到最像的旧线"：
    #    误归旧线会**污染旧线语义**，而且很难发现；误开新线只是多一条线，可纠正。
    #    与项目原则一致：**宁可漏合并，不要误合并**。
    return RouteDecision(
        ACTION_NEW, None, SIGNAL_DEFAULT,
        "没有指代/实体/转折/粘连信号 → 默认新话题（不打扰用户）",
    )
