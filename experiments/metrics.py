"""指标埋点。

规格来源：ARCHITECTURE §7 指标埋点（M1 起生效）

每条请求（对话轮次）记录六个字段（§7 的表）：

    query              用户输入（脱敏可选）
    top1_score         检索质量：第一名分数
    topk_mean_score    检索质量：前 k 名平均分
    layer              命中来源：log / condensed
    latency_ms         端到端延迟
    llm_calls          本轮 LLM 调用次数
    token_usage        输入/输出 token

输出：`data/metrics/YYYY-MM-DD.jsonl`，**逐行追加**（§7 + CODING_STANDARDS §四）。

关于 `layer` 这个字段为什么值得单独记（§7 的说明，值得抄在这里）：
    它区分"召回层坏了"还是"排序层坏了"。
    `layer` 变了但分数没变 → 召回出问题；`layer` 对但排序不合理 → 排序出问题。
    排查时先看这一个字段，能省掉一半时间。

另外按 CODING_STANDARDS §四，每次跑批要把**当时的完整配置**一起落盘，
否则结果无法复现。所以指标行里附带一份配置快照。
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import config

# 多人并发时多个线程会同时 append 同一个 jsonl。
# Windows 上 `open("a")` + 一次 `write` 不保证原子，两个线程的缓冲可能交错，
# 把两个 JSON 粘成一行（读的时候两行都废掉）。串行化这一小段，代价可忽略。
_WRITE_LOCK = threading.Lock()

# §7 要求的六个字段（少一个就算埋点不全）
REQUIRED_FIELDS: tuple[str, ...] = (
    "query", "top1_score", "topk_mean_score", "layer",
    "latency_ms", "llm_calls", "token_usage",
)


def metrics_path(day: datetime | None = None) -> Path:
    """当天的指标文件路径。"""
    moment = day or datetime.now(timezone.utc).astimezone()
    return config.METRICS_DIR / f"{moment.strftime('%Y-%m-%d')}.jsonl"


def build_record(
    query: str,
    metrics: dict[str, Any],
    *,
    session_id: str | None = None,
    redact_query: bool = False,
    extra: dict | None = None,
) -> dict:
    """把一轮的埋点整理成一条记录。

    `redact_query=True` 时只记长度不记原文（§7 写的"脱敏可选"）。
    默认不脱敏 —— 这是自己用的工具，能看到原话才方便排查。
    """
    token_usage = metrics.get("token_usage") or {}
    record: dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "session_id": session_id,
        "query": f"<已脱敏，长度 {len(query)}>" if redact_query else query,
        "top1_score": float(metrics.get("top1_score") or 0.0),
        "topk_mean_score": float(metrics.get("topk_mean_score") or 0.0),
        "layer": metrics.get("source_layer") or metrics.get("layer") or "log",
        "latency_ms": float(metrics.get("latency_ms") or 0.0),
        "retrieval_ms": float(metrics.get("retrieval_ms") or 0.0),
        "llm_calls": int(metrics.get("llm_calls") or 0),
        "token_usage": {
            "prompt": int(token_usage.get("prompt") or 0),
            "completion": int(token_usage.get("completion") or 0),
            "total": int(token_usage.get("total") or 0),
        },
        "llm_backend": metrics.get("llm_backend") or "",
        # 置信度不在 metrics 字典里（它是 state 的独立字段），由调用方显式传进来
        "confidence": metrics.get("confidence") or "",
        # 端到端：整轮（写记忆 + 检索 + 回答）的时间，和 latency_ms（只含 LLM）区分开
        "total_ms": float(metrics.get("total_ms") or 0.0),
        # P4 预留（M1_TASKS §3）：埋点结构体带一个自由字典，
        # 以后加新指标塞这里，不用改表结构
        "extra": dict(extra or {}),

        # ★ 判断"检索行不行"需要的几个数（用户 2026-10-15 要求）
        #
        # 为什么不能只看 top1_score：
        #   · top1 高可能只是"候选只有一条"，不代表召回好；
        #   · top1 低可能整个库就没有相关内容 —— 那不是检索的错；
        #   · 单轮看不出趋势，必须能**聚合**成"最近 N 轮质量如何"。
        "top3_scores": list(metrics.get("top3_scores") or []),
        "hits_count": int(metrics.get("hits_count") or 0),
        "score_spread": float(metrics.get("score_spread") or 0.0),
        "mean_relevance": float(metrics.get("mean_relevance") or 0.0),
        "mean_recency": float(metrics.get("mean_recency") or 0.0),
        "mean_importance": float(metrics.get("mean_importance") or 0.0),
        "drilldown": bool(metrics.get("drilldown")),
        "condensed_candidates": int(metrics.get("condensed_candidates") or 0),
        "gate_applied": bool(metrics.get("gate_applied")),
        "query_domain": metrics.get("query_domain") or "",
        # ★★ 用户反馈：**这条是判断"检索到底有没有用"的唯一真实依据**。
        #
        # 为什么必须有它：`touch_usage()` 早就写好了（记"这条记忆被用过"），
        # 但**生产代码里零调用** —— 也就是说系统完全不知道
        # "上次检索出来的东西有没有帮上忙"。没有这个信号，
        # 谈"动态调权重"就是空谈（没数据可学）。
        #
        # 由 `main.py` 在**下一轮**推断并回填（见 `infer_user_outcome`）：
        #   continued（自然接着聊，最弱但最多的信号）
        #   followup （追问细节 → 上一次回答不够）
        #   corrected（明确纠正 → 上一次答错了）
        #   reasked  （换了说法再问 → 上次没找对）
        "user_outcome": metrics.get("user_outcome") or "",

        # ★★ 前缀缓存（2026-10-16 加的）：**"省了多少钱"的唯一度量**。
        #
        # 为什么必须记：命中部分按**更低单价**计费，所以命中率和 token 数同等重要。
        # 实测（一次真实调用，长前缀 + 短问题）：
        #     第 1 次（冷）      hit=0       miss=14406
        #     第 2 次（同前缀）  hit=14208   miss=198   ← 98.6%
        #
        # ⚠️ 在这之前一个缓存字段都没记 —— 所以"固定前缀能不能省钱"这类问题
        #    在项目里**无法回答**（只能靠推断，而推断可能错）。
        "cache_hit_tokens": int(metrics.get("cache_hit_tokens") or 0),
        "cache_miss_tokens": int(metrics.get("cache_miss_tokens") or 0),
        "cache_hit_rate": float(metrics.get("cache_hit_rate") or 0.0),

        # §四 可复现性：把当时的配置一起落盘
        "config": config.snapshot(),
    }
    return record


def log_turn(
    query: str,
    metrics: dict[str, Any],
    *,
    session_id: str | None = None,
    confidence: str = "",
    redact_query: bool = False,
    extra: dict | None = None,
) -> Path:
    """把一轮埋点逐行追加到当天的 jsonl。返回写入的文件路径。"""
    config.ensure_dirs()
    merged = dict(metrics)
    if confidence:
        merged["confidence"] = confidence
    record = build_record(
        query, merged, session_id=session_id, redact_query=redact_query, extra=extra
    )
    path = metrics_path()
    line = json.dumps(record, ensure_ascii=False) + "\n"
    with _WRITE_LOCK:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line)
    return path


def read_records(path: Path | None = None, limit: int | None = None) -> list[dict]:
    """读回指标记录（验证脚本和以后的分析用）。

    解析不出来的行**跳过并计数**，不让一行脏数据把整个分析搞崩。
    """
    target = path or metrics_path()
    if not target.is_file():
        return []
    records: list[dict] = []
    for line in target.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    if limit is not None:
        return records[-limit:]
    return records


def missing_fields(record: dict) -> list[str]:
    """检查一条记录缺了 §7 的哪些字段。"""
    return [name for name in REQUIRED_FIELDS if name not in record]


# ---------------------------------------------------------------- 用户反馈（判断检索行不行的唯一真实依据）
#
# 用户 2026-10-15：
#   > 万一冷静期之中明显发现检索的不怎么行是不是
#   > 正常服务时除开要输出日志，貌似还要输出别的，不然不好判断
#
# 问题正在于：**日志里没有"用户后来怎样了"**。
# top1_score 高不高，只能说明"检索觉得自己找到了"，
# 说明不了"用户觉得有没有用"。所以必须把用户**下一句话**当信号。
#
# ## 为什么用规则推断，而不是让 LLM 判断
#   · 零成本（不调 LLM）；
#   · 规则**可审计** —— 用户能看懂"为什么这轮被标成 corrected"；
#   · 宁可漏判也不误判：认不出来就标 `continued`（最弱），
#     不乱标 `corrected` —— 误判会让"检索质量"这个指标本身变脏。
#
# ## 为什么不回填进日志文件
#   `metrics.py` 的设计是**逐行追加**（崩溃安全、并发安全）。
#   要回填就得重写整个文件 —— 那会把这个设计弄坏。
#   所以推断放在**读取时**做（`annotate_outcomes`），日志文件保持只追加。

OUTCOME_CONTINUED = "continued"   # 自然接着聊（最弱、但数量最多的信号）
OUTCOME_FOLLOWUP = "followup"     # 追问细节 → 上一次的回答**不够**
OUTCOME_CORRECTED = "corrected"   # 明确纠正 → 上一次**答错了**
OUTCOME_REASKED = "reasked"       # 换了说法再问 → 上一次**没找对**

# ⚠️ 词表要**保守**：只放明确表达"上次不对/不够"的说法。
#    宁可漏判（标成 continued），也不要误判 —— 误判会污染质量指标。
_CORRECT_HINTS = (
    "不对", "不是这个", "错了", "你搞错", "记错", "不是这样", "我没有说",
    "我没说", "谁说", "哪来的", "不是我", "搞混了",
)
_FOLLOWUP_HINTS = (
    "详细", "再讲讲", "展开", "具体说说", "接着说", "还有呢", "为什么",
    "举个例子", "再多说", "细说",
)
_REASK_HINTS = (
    "换个说法", "重新问", "再说一遍", "我刚说的", "我前面说",
    "你没看到", "你怎么不记得", "不是刚才那个",
)


def infer_user_outcome(next_query: str) -> str:
    """从**下一轮**的提问里推断上一轮的结果。认不出来就返回 `continued`。"""
    text = (next_query or "").strip()
    if not text:
        return OUTCOME_CONTINUED
    for hints, outcome in (
        (_CORRECT_HINTS, OUTCOME_CORRECTED),
        (_REASK_HINTS, OUTCOME_REASKED),
        (_FOLLOWUP_HINTS, OUTCOME_FOLLOWUP),
    ):
        if any(hint in text for hint in hints):
            return outcome
    return OUTCOME_CONTINUED


def annotate_outcomes(records: list[dict]) -> list[dict]:
    """给每轮补一个 `inferred_outcome`：用**下一轮**的提问推断这一轮的结果。

    ⚠️ 同一会话才推断（跨会话的下一轮和上一轮回不上）。
    最后一轮没有"下一句"，所以保持空串（**不要瞎猜它成功了**）。
    """
    out: list[dict] = []
    for i, rec in enumerate(records):
        item = dict(rec)
        nxt = records[i + 1] if i + 1 < len(records) else None
        same_session = (
            nxt is not None
            and (nxt.get("session_id") or "") == (rec.get("session_id") or "")
            and bool(rec.get("session_id"))
        )
        item["inferred_outcome"] = (
            infer_user_outcome(str(nxt.get("query") or "")) if same_session else ""
        )
        out.append(item)
    return out


def summarize_retrieval(records: list[dict], *, recent: int = 50) -> dict:
    """把最近 N 轮聚合成"检索质量摘要" —— 一眼看出**行不行**。

    这是用户要的"输出别的"：光有逐轮的 jsonl 看不出趋势，
    而且**判断不了"是不是普遍变差"**。聚合之后才能回答：

        · 命中率多少？（一条都没命中的比例）
        · top1 分数集中在哪？（都挤在低分区 = 检索普遍不准）
        · 下钻比例？（老是下钻 = L2 不够用，压缩白做）
        · 用户反馈分布？（corrected 多 = 真的答错了）
    """
    rows = annotate_outcomes(records)[-recent:] if recent else annotate_outcomes(records)
    n = len(rows)
    if n == 0:
        return {"n": 0}

    def _mean(values: list[float]) -> float:
        return sum(values) / len(values) if values else 0.0

    top1 = [float(r.get("top1_score") or 0.0) for r in rows]
    hit_counts = [int(r.get("hits_count") or 0) for r in rows]
    outcomes: dict[str, int] = {}
    for r in rows:
        key = str(r.get("inferred_outcome") or "").strip()
        if key:
            outcomes[key] = outcomes.get(key, 0) + 1

    # ★ 前缀缓存（"省了多少钱"的唯一度量）
    cache_hit = sum(int(r.get("cache_hit_tokens") or 0) for r in rows)
    cache_miss = sum(int(r.get("cache_miss_tokens") or 0) for r in rows)
    cache_total = cache_hit + cache_miss

    return {
        "n": n,
        "hit_rate": round(sum(1 for c in hit_counts if c > 0) / n, 4),
        "mean_top1": round(_mean(top1), 6),
        "zero_hit": sum(1 for c in hit_counts if c == 0),
        "mean_hits": round(_mean([float(c) for c in hit_counts]), 3),
        "drilldown_rate": round(
            sum(1 for r in rows if r.get("drilldown")) / n, 4),
        "low_conf_rate": round(
            sum(1 for r in rows if str(r.get("confidence")) == "low") / n, 4),
        "mean_relevance": round(_mean([float(r.get("mean_relevance") or 0.0) for r in rows]), 6),
        "mean_recency": round(_mean([float(r.get("mean_recency") or 0.0) for r in rows]), 6),
        "mean_importance": round(_mean([float(r.get("mean_importance") or 0.0) for r in rows]), 6),
        "layers": _count_by(rows, "layer"),
        "outcomes": outcomes,
        # ★ 成本相关：前缀缓存 + token 总量
        "cache_hit_tokens": cache_hit,
        "cache_miss_tokens": cache_miss,
        "cache_hit_rate": round(cache_hit / cache_total, 4) if cache_total else 0.0,
        "prompt_tokens_total": sum(
            int((r.get("token_usage") or {}).get("prompt") or 0) for r in rows),
        "completion_tokens_total": sum(
            int((r.get("token_usage") or {}).get("completion") or 0) for r in rows),
    }


def _count_by(rows: list[dict], key: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in rows:
        value = str(r.get(key) or "").strip()
        if value:
            out[value] = out.get(value, 0) + 1
    return out


def summarize(records: list[dict]) -> dict:
    """把一批指标汇总成几个数，用于对比表（批次 6 的自证会用到）。"""
    if not records:
        return {"count": 0}
    count = len(records)
    total_tokens = sum(int((r.get("token_usage") or {}).get("total") or 0) for r in records)
    latencies = [float(r.get("latency_ms") or 0.0) for r in records]
    top1 = [float(r.get("top1_score") or 0.0) for r in records]
    hits = sum(1 for r in records if float(r.get("top1_score") or 0.0) > 0.0)
    return {
        "count": count,
        "tokens_total": total_tokens,
        "tokens_avg": round(total_tokens / count, 1),
        "latency_avg_ms": round(sum(latencies) / count, 1),
        "latency_max_ms": round(max(latencies), 1),
        "top1_avg": round(sum(top1) / count, 4),
        "turns_with_hit": hits,
        "hit_rate": round(hits / count, 4),
        "layers": sorted({r.get("layer") for r in records}),
    }
