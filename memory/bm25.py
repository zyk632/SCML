"""BM25 —— 关键词路召回（就是用户那张图里的第 ③ 级那一半）。

## 为什么需要它（本机实测得出的必要性）

实测（`检索索引实测.md`）发现：**本地小模型对中文的分数被压得很扁** ——
- 任何两句中文的余弦都落在 0.3–0.5
- 用阈值 0.6 切，**一个都切不掉（0%）**
- "同领域"（0.493）和"同原理"（0.499）几乎一样高
→ **向量相似度在"字面精确匹配"这件事上基本无能**。

而 BM25 恰好补这个短板：它是**精确词匹配 + 词频饱和 + 文档长度归一**，
"这个词出现了没有"是它回答得最准的问题。

设计原则 7（确定性优先）也支持它：BM25 是**确定性算法，零 LLM、零成本**。

## 中文怎么办（一个必须处理的现实问题）

BM25 原本按空格分词，中文没有空格。这里用 **CJK 2-gram**（相邻两字成词）：
    "微分方程" → 微分、分方、方程

为什么是 2-gram 而不是更复杂的：规格的参考资产里
（`deepseek-study-bot` 的关键词检索）用的就是 **CJK 2-gram + IDF + 权威加权**，
是已在真实项目里跑过的做法。**不重造已经验证过的东西。**

## 与向量路的组合方式

**并行两路，分数归一后融合**（不是二选一）——
规格附录 L.7 原文："标签作为**第三路召回**，与**向量路、关键词路**并行融合"。

所以本模块只负责**出分数**，融合由调用方（或 `blend_scores`）做。
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable

# BM25 的两个标准参数（业界默认值，来源：Robertson & Zaragoza 的 BM25 原始形式）
K1 = 1.5   # 词频饱和：词频再高，贡献也趋近 (k1+1) 倍上限
B = 0.75   # 文档长度归一强度：0 = 不归一，1 = 完全归一

# 中文/日文/韩文范围（用来决定要不要切 2-gram）
_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]")
# 连续的拉丁字母/数字（英文词、代码标识符、数字）
_LATIN = re.compile(r"[a-zA-Z0-9_]+")


def tokenize(text: str) -> list[str]:
    """分词：中文切 2-gram，英文数字按整词。

    为什么中文要切 2-gram 而不是单字：
        单字太泛（"的""是""了"到处都是），区分度差；
        而中文里**两字成词**占绝大多数（"微分""方程""概率"）。
        代价是会产生一些跨词的碎片（"分方"），但 BM25 的 IDF 会自动压低
        那些高频碎片的权重 —— 不需要额外过滤停用词。

    为什么要保留英文整词：代码标识符（`get_embedding_dimension`）、
        英文术语（`BM25`）被切开就没意义了。
    """
    if not text:
        return []

    tokens: list[str] = []
    # 先把连续 CJK 串拿出来切 2-gram，其余按拉丁词处理
    i = 0
    length = len(text)
    while i < length:
        char = text[i]
        if _CJK.match(char):
            # 收集连续的 CJK 串
            start = i
            while i < length and _CJK.match(text[i]):
                i += 1
            run = text[start:i]
            if len(run) == 1:
                tokens.append(run)          # 单个汉字也要能匹配
            else:
                tokens.extend(run[j:j + 2] for j in range(len(run) - 1))
        else:
            match = _LATIN.match(text, i)
            if match:
                tokens.append(match.group().lower())
                i = match.end()
            else:
                i += 1
    return tokens


@dataclass(slots=True)
class BM25Index:
    """一个极简的 BM25 倒排索引。

    规模假设：几百到几千条记忆 → **全内存、暴力打分是毫秒级**，
    所以不建磁盘索引、不做分块。（和 `store` 那边不用向量数据库是同一个判断。）
    """

    k1: float = K1
    b: float = B
    _doc_freq: Counter = field(default_factory=Counter)      # 词 → 出现过它的文档数
    _doc_len: dict[str, int] = field(default_factory=dict)   # 文档 id → 词数
    _postings: dict[str, Counter] = field(default_factory=dict)  # 词 → {文档 id: 词频}
    _total_len: int = 0

    # ---------- 建索引
    def add(self, doc_id: str, text: str) -> None:
        """加一篇文档。**重复加同一个 id 不重复计数**（幂等）。"""
        if doc_id in self._doc_len:
            self.remove(doc_id)
        tokens = tokenize(text)
        if not tokens:
            # 空文档也要登记，否则它会被当成"不存在"
            self._doc_len[doc_id] = 0
            return
        counts = Counter(tokens)
        self._doc_len[doc_id] = len(tokens)
        self._total_len += len(tokens)
        for term, freq in counts.items():
            self._postings.setdefault(term, Counter())[doc_id] = freq
            self._doc_freq[term] += 1

    def remove(self, doc_id: str) -> None:
        """移除一篇文档（幂等：不存在就什么都不做）。"""
        if doc_id not in self._doc_len:
            return
        old_len = self._doc_len.pop(doc_id)
        self._total_len -= old_len
        for term, postings in list(self._postings.items()):
            if doc_id in postings:
                del postings[doc_id]
                self._doc_freq[term] -= 1
                if self._doc_freq[term] <= 0:
                    del self._doc_freq[term]
                    del self._postings[term]

    def add_all(self, records: Iterable[dict], *, id_of=None, text_of=None) -> int:
        """批量建索引，返回篇数。"""
        read_id = id_of or (lambda r: str(r.get("id", "")))
        read_text = text_of or (lambda r: str(r.get("content") or ""))
        count = 0
        for record in records:
            doc_id = read_id(record)
            if not doc_id:
                continue
            self.add(doc_id, read_text(record))
            count += 1
        return count

    # ---------- 查询
    @property
    def size(self) -> int:
        return len(self._doc_len)

    def idf(self, term: str) -> float:
        """标准 BM25 的 IDF（带 +0.5 平滑，避免除零和负值）。

        用 log(1 + (N - df + 0.5)/(df + 0.5)) 这种**恒正**的写法：
        经典写法 (N-df+0.5)/(df+0.5) 在高频词（df > N/2）上会给出负 IDF，
        导致"出现这个词反而扣分" —— 那是个已知的坑，这里避开。
        """
        n = self.size
        if n == 0:
            return 0.0
        df = self._doc_freq.get(term, 0)
        if df == 0:
            return 0.0
        return math.log(1.0 + (n - df + 0.5) / (df + 0.5))

    def score(self, query: str, doc_id: str) -> float:
        """给一篇文档打分。"""
        if doc_id not in self._doc_len:
            return 0.0
        tokens = tokenize(query)
        if not tokens:
            return 0.0
        doc_len = self._doc_len[doc_id]
        avg_len = (self._total_len / self.size) if self.size else 0.0
        if avg_len <= 0:
            return 0.0

        total = 0.0
        for term in set(tokens):
            freq = self._postings.get(term, {}).get(doc_id, 0)
            if not freq:
                continue
            idf = self.idf(term)
            if idf <= 0:
                continue
            denom = freq + self.k1 * (1 - self.b + self.b * doc_len / avg_len)
            total += idf * (freq * (self.k1 + 1)) / denom if denom else 0.0
        return total

    def search(self, query: str, top_k: int = 10) -> list[tuple[str, float]]:
        """返回 `[(文档 id, 分数)]`，按分数降序。

        只对**查询词真正出现过的文档**打分（走倒排），不扫全库 ——
        这是 BM25 比暴力向量快的地方。
        """
        tokens = set(tokenize(query))
        if not tokens:
            return []
        candidates: set[str] = set()
        for term in tokens:
            candidates.update(self._postings.get(term, {}).keys())
        if not candidates:
            return []
        scored = [(doc_id, self.score(query, doc_id)) for doc_id in candidates]
        scored = [(d, s) for d, s in scored if s > 0]
        scored.sort(key=lambda pair: (-pair[1], pair[0]))  # 同分用 id 兜底，保证可复现
        return scored[:top_k]


# ------------------------------------------------------------------ 融合

def blend_scores(
    vector_scores: dict[str, float],
    keyword_scores: dict[str, float],
    *,
    weight: float = 0.5,
) -> dict[str, float]:
    """把向量路和关键词路的分数融合成一路。

    ## 为什么必须先归一化再融合

    两路的量纲完全不同：余弦在 [0,1] 附近，BM25 是**无上界**的正数
    （词频越高、IDF 越大，分越高）。直接相加的话 BM25 会**单方面压倒**余弦。

    做法：各自按**本路最高分**归一（除以 max），再按 `weight` 加权。
    这是 `weight` 能解释成"向量路占多少"的唯一前提。

    ## `weight` 怎么理解
        `weight=0.5` → 两路等权
        `weight=0.7` → 向量路占七成（语义为主，适合抽象提问）
        `weight=0.3` → 关键词路占七成（字面为主，适合精确术语/代码标识符）

    只在一路里出现的文档，另一路按 0 计 —— **不丢弃**，
    因为"只有向量命中"和"只有关键词命中"都是真实信号。
    """
    def normalize(scores: dict[str, float]) -> dict[str, float]:
        top = max(scores.values()) if scores else 0.0
        if top <= 0:
            return {k: 0.0 for k in scores}
        return {k: v / top for k, v in scores.items()}

    vec = normalize(vector_scores)
    key = normalize(keyword_scores)
    ids = set(vec) | set(key)
    return {
        doc_id: weight * vec.get(doc_id, 0.0) + (1 - weight) * key.get(doc_id, 0.0)
        for doc_id in ids
    }
