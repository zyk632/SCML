"""L1 现象层：**零 LLM 的确定性统计**（2026-10-23 主线）。

## 为什么不是"再写一张摘要"

`分层映射.md` 的规格：

> L1 现象级 = **确定性统计观察**（零 LLM），判据是**可数**。
> 例："他 1,639 条发言里 161 条在催继续"；"82.5% 的发言在 200 字以内"。

摘要属于 L2（LLM 归纳），不是 L1。把摘要塞进 L1 会让"统计垫底"变成
第二个主观层，下游会误以为它有可核对依据。

## 最小闭环

    L0 原始记录（同一 session）
      → 统计：条数 / 长度 / 问句 / 决策 / 自我提及 / 领域 / 高频词
      → 写一条 `type=summary, domain=l1_stat`，source_refs 指回 L0
      → L2 提取时把这段统计注入 prompt，extraction_path = L0→L1→L2

## 不做的事

- 不判断"这条现象该不该升 L2"：L1 只是统计，不自动升层；
- 不替代 L0：source_refs 永远指回原话，统计错了能核对；
- 不追求漂亮：数字和分母都写出来，宁可难看也不模糊。
"""

from __future__ import annotations

import hashlib
import re
import statistics
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import config

# 浓缩层里 L1 的 domain 标记（规格：summary + domain=l1_stat）
DOMAIN_L1_STAT = "l1_stat"
L1_EXTRACTION_PATH = "L0→L1"

_QUESTION_RE = re.compile(r"[?？]|吗|呢|怎么|为什么|为啥|什么|哪|多少|是不是")
_DECISION_RE = re.compile(r"决定|打算|计划|以后|不再|从今|要开始|准备")
_SELF_RE = re.compile(r"我|咱")
_CORRECTION_RE = re.compile(r"不是|错了|纠正|改|不对|重新")
_WORD_RE = re.compile(r"[\u4e00-\u9fff]{2,4}")

_STOPWORDS = {
    "这个", "那个", "什么", "怎么", "就是", "还是", "可以", "觉得",
    "然后", "现在", "真的", "有点", "一个", "不是", "没有", "因为",
    "所以", "但是", "如果", "自己", "我们", "他们", "你们",
}


@dataclass
class L1Stats:
    session_id: str
    total: int
    users: int
    assistants: int
    user_lengths: list[int]
    question_count: int
    decision_count: int
    self_count: int
    correction_count: int
    domains: dict[str, int]
    top_words: list[tuple[str, int]]
    record_ids: list[str] = field(default_factory=list)
    content: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


def _median(values: list[int]) -> int:
    return int(statistics.median(values)) if values else 0


def _pct(part: int, total: int) -> int:
    return round(part * 100 / total) if total else 0


def build_l1_stats(
    records: list[dict],
    *,
    session_id: str | None = None,
    now: datetime | None = None,
) -> L1Stats | None:
    """从一批 L0 记录算 L1 统计。太少/没有用户消息 → 不产出（返回 None）。"""
    usable = [
        r for r in records
        if str(r.get("type") or "") in {"user_msg", "assistant_msg"}
        and str(r.get("content") or "").strip()
    ]
    if len(usable) < int(config.L1_MIN_RECORDS):
        return None
    users = [r for r in usable if r.get("type") == "user_msg"]
    assistants = [r for r in usable if r.get("type") == "assistant_msg"]
    if len(users) < int(config.L1_MIN_USER_MESSAGES):
        return None

    sid = session_id or str(usable[0].get("session_id") or "")
    user_lengths = [len(str(r.get("content") or "")) for r in users]
    question_count = sum(
        1 for r in users if _QUESTION_RE.search(str(r.get("content") or ""))
    )
    decision_count = sum(
        1 for r in users if _DECISION_RE.search(str(r.get("content") or ""))
    )
    self_count = sum(1 for r in users if _SELF_RE.search(str(r.get("content") or "")))
    correction_count = sum(
        1 for r in users if _CORRECTION_RE.search(str(r.get("content") or ""))
    )

    domains = Counter(str(r.get("domain") or "other") for r in usable)
    words: Counter[str] = Counter()
    for r in users:
        for word in _WORD_RE.findall(str(r.get("content") or "")):
            if word not in _STOPWORDS:
                words[word] += 1
    top_words = [(w, n) for w, n in words.most_common(3) if n >= 2]

    short = sum(1 for n in user_lengths if n <= 20)
    long_ = sum(1 for n in user_lengths if n > 200)

    lines = [
        f"L1 现象（session={sid[:8] or '未知'}；共 {len(usable)} 条：用户 {len(users)} / 助手 {len(assistants)}）",
        f"- 用户消息长度：中位 {_median(user_lengths)} 字；≤20 字 {short} 条（{_pct(short, len(users))}%）；>200 字 {long_} 条",
        f"- 疑问表达：{question_count} 条（{_pct(question_count, len(users))}% 的用户消息）",
        f"- 决策/计划：{decision_count} 条；自我提及：{self_count} 条；纠正/否定：{correction_count} 条",
        "- 领域分布：" + "、".join(f"{k} {v}" for k, v in domains.most_common(3)),
    ]
    if top_words:
        lines.append("- 高频词：" + "、".join(f"{w}（{n} 次）" for w, n in top_words))
    else:
        lines.append("- 高频词：无（没有重复 ≥2 的词）")
    content = "\n".join(lines)

    meta = {
        "l1_version": 1,
        "session_id": sid,
        "total": len(usable),
        "users": len(users),
        "assistants": len(assistants),
        "user_length_median": _median(user_lengths),
        "short_ratio": _pct(short, len(users)),
        "question_count": question_count,
        "decision_count": decision_count,
        "self_count": self_count,
        "correction_count": correction_count,
        "domains": dict(domains),
        "top_words": [{"word": w, "count": n} for w, n in top_words],
        "computed_at": (now or datetime.now(timezone.utc)).astimezone().isoformat(
            timespec="seconds"
        ),
    }
    return L1Stats(
        session_id=sid,
        total=len(usable),
        users=len(users),
        assistants=len(assistants),
        user_lengths=user_lengths,
        question_count=question_count,
        decision_count=decision_count,
        self_count=self_count,
        correction_count=correction_count,
        domains=dict(domains),
        top_words=top_words,
        record_ids=[str(r.get("id")) for r in usable if r.get("id")],
        content=content,
        meta=meta,
    )


def l1_id(stats: L1Stats) -> str:
    """确定性 id：同一批 L0 记录重放不会堆出第二张 L1。"""
    raw = "|".join([stats.session_id, *sorted(stats.record_ids)])
    return "l1_" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]
