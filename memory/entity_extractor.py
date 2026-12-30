"""实体抽取：从一句话里认出"专有名词"（项目名、公司、产品、技术名）。

## 为什么需要它

`memory/thread_router.py` 的 ② 信号（实体命中）**比词表可靠得多**：
实测（`决策记录.md` 第 44.6）里，词表外的说法全靠实体救回来。

但那个测试里**实体表是手工给的**。真实环境里没人手工维护 —— 得抽。

## ⚠️ 这个模块的定位：**高精度、低召回**

中文没有空格、没有大小写，**规则抽取天然抽不全**。所以这里刻意只做
**几乎不会错**的那几类：

| 类别 | 例子 | 精度 | 召回 |
|---|---|---|---|
| **已知实体匹配** | 已知"某公司" → 文里出现就命中 | 很高 | 取决于已知表 |
| **引号/书名号里的内容** | 「某公司」、《三体》、"天才少年" | 高 | 低（用户不一定会加引号） |
| **英文/数字 token** | GPT-4、bge-small-zh、asyncio、Python3 | 高 | 低（只覆盖英文名） |

**刻意不做的事**（做了会制造假实体，污染话题线）：

- ❌ 不做"这个词看起来像名词"的判断 —— 中文没有形态标记，猜不准
- ❌ 不把整个短句当一个实体
- ❌ 不抽单字（"我"、"你"、"这" 这种）
- ❌ 不抽纯数字（"三天"、"2026" 不是实体）

**为什么宁可漏**：漏了 → `thread_router` 走保守路径（clarify / 新话题），
代价小且可纠正；抽错了 → 把不相干的线连起来，**污染且难发现**（第 43.4）。

## 与 `thread_router` 的关系

```
thread_router 需要：这条消息里有哪些实体
        ↑
entity_extractor 提供：extract_entities(text, known=已有线里的实体)
```

`known` 传进去，就能把"已知实体"在文里的出现找出来 ——
**这是目前最可靠的一路**（因为已知实体来自真实话题线，不是猜的）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

# 实体种类（给审计用：为什么把它当实体）
KIND_KNOWN = "known"        # 命中了已知实体表
KIND_QUOTED = "quoted"      # 引号/书名号里
KIND_ENGLISH = "english"    # 英文/数字 token

# 各类的初始置信度（仅用于排序/调试，不参与最终判断）
CONFIDENCE = {
    KIND_KNOWN: 0.95,
    KIND_QUOTED: 0.90,
    KIND_ENGLISH: 0.85,
}

# 引号类定界符（成对）。
#
# ⚠️ 用 unicode 转义而不是直接写弯引号 —— 本项目踩过一次
#    "中文引号当定界符"导致的 SyntaxError（错在下一行，很难定位）。
#    写成 \u300c 这种形式，既清楚又不会和字符串定界符打架。
#
# 只收中文引号和书名号：英文直引号 "..." 太容易和代码/缩写混淆，不收。
_QUOTE_PAIRS: tuple[tuple[str, str], ...] = (
    ("\u300c", "\u300d"),   # 「 」
    ("\u300e", "\u300f"),   # 『 』
    ("\u300a", "\u300b"),   # 《 》
    ("\u201c", "\u201d"),   # 左右双弯引号
    ("\u2018", "\u2019"),   # 左右单弯引号
)

# 英文/数字 token：字母开头，允许 字母数字 . _ - 的复合名
# 例：GPT-4 / bge-small-zh-v1.5 / asyncio / Python3 / v2.161.0
_ENGLISH_RE = re.compile(r"[A-Za-z][A-Za-z0-9._\-]{1,29}")

# 至少要这么长才算候选（太短的英文多半是变量名/缩写噪声）
_MIN_ENGLISH_LEN = 2

# 引号里内容的最大长度。超过就不当实体（多半是整句引用）。
#
# 为什么是 10：实体名一般很短（"天才少年计划" 6 字、"清华大学计算机系" 8 字），
# 超过 10 字的引号内容绝大多数是在引用一句话。英文名不受这个限制（走另一路）。
_MAX_QUOTED_LEN = 10

# 引号里出现这些标点 → 是句子，不是实体。
#
# 这条比"长度"更准：`她说「我今天真的很累」` 只有 8 字，
# 但那是**一句话**，不该被当成实体名（挂到话题线上会污染）。
_SENTENCE_PUNCT = "，。？！；、,.;?!~…"


@dataclass(frozen=True)
class Entity:
    """一个抽出来的实体。"""

    text: str
    kind: str
    confidence: float

    def __str__(self) -> str:
        return f"{self.text}({self.kind})"


def _clean(text: str) -> str:
    return (text or "").strip()


def _from_known(text: str, known: Iterable[str]) -> list[Entity]:
    """已知实体：**子串匹配**（最可靠的一路）。

    ⚠️ 为什么用子串而不是分词匹配：
       中文没有空格，"我申请了某公司的天才少年" 里 "某公司" 是子串。
       分词器未必能把"某公司"切出来（它不是词表里的词）。
       子串匹配没有这个问题 —— 代价是可能误命中（见下面的长度保护）。
    """
    found: list[Entity] = []
    seen: set[str] = set()
    for raw in known:
        name = _clean(str(raw))
        if not name or name in seen:
            continue
        if len(name) < 2:            # 单字实体太容易误命中
            continue
        if name in text:
            seen.add(name)
            found.append(Entity(name, KIND_KNOWN, CONFIDENCE[KIND_KNOWN]))
    return found


def _from_quotes(text: str) -> list[Entity]:
    """引号/书名号里的内容。"""
    found: list[Entity] = []
    seen: set[str] = set()
    for left, right in _QUOTE_PAIRS:
        start = 0
        while True:
            i = text.find(left, start)
            if i < 0:
                break
            j = text.find(right, i + 1)
            if j < 0:
                break
            inner = _clean(text[i + 1: j])
            start = j + 1
            if not inner or len(inner) > _MAX_QUOTED_LEN:
                continue
            # 含句子标点 → 是"一句话"，不是实体名
            if any(p in inner for p in _SENTENCE_PUNCT):
                continue
            if inner in seen:
                continue
            seen.add(inner)
            found.append(Entity(inner, KIND_QUOTED, CONFIDENCE[KIND_QUOTED]))
    return found


# 什么时候一个英文 token 才**像名字/标识符**（2026-10-26 修）
#
# 踩到的事：用户把一份英文审稿意见的截图发过来，OCR 之后
# "Overall assessment: Definite reject ... Table 1 ... CIFAR-100 VGG16 ..."
# 里的**每个普通英文单词**都被当成实体（Overall/assessment/Please/those/clean…），
# 于是这句话"命中实体"→ 归到了同一条旧线，而那条线的实体列表里也早被
# 这些垃圾词占满了 → **以后任何英文截图都会归进去**。
#
# 判据：像"名字/型号/代码标识符"才收，普通单词不收。
_CAMEL_RE = re.compile(r"^[A-Z][a-z]+[A-Z]")


def _looks_like_name(token: str) -> bool:
    """`Q11` / `CIFAR-100` / `VGG16` / `get_embedding_dimension` / `GPU` / `DeepSeek` 算；
    `Overall` / `assessment` / `Table` / `Please` / `those` **不算**。
    """
    if any(ch.isdigit() for ch in token):
        return True
    if any(ch in token for ch in "._-"):
        return True
    if token.isupper() and len(token) >= 2:
        return True
    return bool(_CAMEL_RE.match(token))


def _from_english(text: str) -> list[Entity]:
    """英文/数字 token —— 只收像名字/标识符的，普通单词当噪声丢掉。"""
    found: list[Entity] = []
    seen: set[str] = set()
    for match in _ENGLISH_RE.finditer(text):
        token = match.group(0).strip("._-")
        if len(token) < _MIN_ENGLISH_LEN:
            continue
        if not _looks_like_name(token):
            continue
        key = token.lower()
        if key in seen:
            continue
        seen.add(key)
        found.append(Entity(token, KIND_ENGLISH, CONFIDENCE[KIND_ENGLISH]))
    return found


def extract_entities(
    text: str,
    *,
    known: Iterable[str] = (),
    max_entities: int = 20,
) -> list[Entity]:
    """从一段话里抽实体。

    参数：
        text          用户说的话
        known         已知实体名（来自已有话题线的 `Thread.entities`）——
                      **这是目前最可靠的一路**，应尽量传
        max_entities  上限（防止长文本抽出几十个）

    返回按"出现位置"排序的实体列表（同名的只留一个，取置信度最高的那类）。

    **不会抛异常**：输入空/None 返回空列表。
    """
    raw = _clean(text)
    if not raw:
        return []

    candidates: list[Entity] = []
    candidates.extend(_from_known(raw, known))
    candidates.extend(_from_quotes(raw))
    candidates.extend(_from_english(raw))

    # 同名去重：保留置信度最高的那个 kind
    best: dict[str, Entity] = {}
    for entity in candidates:
        existing = best.get(entity.text)
        if existing is None or entity.confidence > existing.confidence:
            best[entity.text] = entity

    # 按在原文里第一次出现的位置排序（让输出稳定、可复现）
    ordered = sorted(
        best.values(),
        key=lambda e: (raw.find(e.text), -e.confidence, e.text),
    )
    return ordered[:max_entities]


def entity_names(text: str, *, known: Iterable[str] = ()) -> list[str]:
    """只要名字（`thread_router` 用这个就够）。"""
    return [e.text for e in extract_entities(text, known=known)]
