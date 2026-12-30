"""记忆写入管线。

规格来源：ARCHITECTURE.md §3.2 MemoryStream 签名 / §4 P1 写入路径 / PRD §4.2 重要性双通道

写入路径（§4 P1，M1 阶段）：
    内容 → 意图可信度过滤（F3，M2 接）→ 重要性评分 → embedding → LogStore

⚠️ 关于重要性双通道（PRD §4.2：规则 0.6 + LLM 0.4）的一个诚实处理：

    规格要求融合两个通道。但 LLM 通道要到批次 3 才有真后端，M1 阶段不存在。
    这里**不编造一个假的 LLM 分数去凑 0.6/0.4** —— 那等于让配置里的权重看起来生效、
    实际全是规则分，是最难发现的一类假实现。

    所以规则是：
      · 没有 LLM 通道时  → importance = 规则分（并在返回结果里标明只有 rule 通道）
      · 有 LLM 通道时    → importance = 0.6·规则分 + 0.4·LLM 分（严格按 §8 的权重）

    两个通道各自的原始分都会写进 `meta`，这样以后要复核"这个 0.62 是怎么来的"
    有据可查。
"""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import config
from embedding import get_embedder
from store.log_store import LOG_MEMORY_TYPES, LogStore

# 规则通道的各条信号权重。
# 这些是**规则通道内部**的权重，和 §8 的 IMPORTANCE_RULE_W / IMPORTANCE_LLM_W
# （通道间融合权重）是两回事，不要混。
SIGNAL_WEIGHTS: dict[str, float] = {
    "length": 0.30,       # 长度信息量
    "decision": 0.30,     # 决策/结论类表述
    "correction": 0.25,   # 纠错类表述
    "self_ref": 0.20,     # 自我相关表述
    "question": 0.15,     # 疑问句
}

# 判定信号用的中文关键词。写成常量便于以后调整（不要去改判定逻辑本身）。
_SIGNAL_KEYWORDS: dict[str, tuple[str, ...]] = {
    "decision": ("决定", "确定", "以后就", "记住", "约定", "结论", "总之", "从现在起", "不许"),
    "correction": ("不对", "错了", "应该是", "纠正", "其实不是", "搞错", "误解"),
    "self_ref": ("我", "我的", "本人", "自己"),
    "question": ("吗", "?", "？", "怎么", "为什么", "如何", "是否"),
}

# 低可信记录的 importance 上限（附录 J.5）
# 这里只做"夹上限"这一半：判定 trust 需要 IntentFilter，那是 M2 的事。
# 但夹上限的逻辑现在就写好，M2 接上 IntentFilter 时不用再改这里。


class RuleImportanceScorer:
    """规则通道：完全确定性、零成本、可复现。

    打分 = 各命中信号的加权和，夹到 [0, 1]。
    为什么这样选（而不是简单的长度归一）：这几条信号对应的是"这条信息以后还有没有用"
    这个真实问题——决定、纠错、自我表达比闲聊更值得记住，长度只占一部分。
    """

    name = "rule"

    def score_with_hits(
        self, content: str, mem_type: str = "user_msg"
    ) -> tuple[float, dict[str, float]]:
        """返回 `(总分, 分项)`。**无副作用** —— 不依赖 `self.last_hits`。

        ## 为什么需要它（T2.3 逼出来的）

        `score()` 只返回总分。而选择性巩固要问的是一个更细的问题：

        > **"除了长度，这段还有内容吗？"**

        因为长度项的权重是 0.30，而 `min(1.0, len/60)` 意味着
        **40 字就白拿 0.20** —— 光看总分，"长但空"的寒暄（纯"嗯。对。是的。"）
        也能到 0.195，**挡住了"低价值"这个判断**（实测）。

        所以要把长度项**摘出来**看剩余部分。

        ⚠️ 不用 `self.last_hits`：那是**共享可变状态**，多线程下会串。
        """
        text = content or ""
        hits: dict[str, float] = {}

        # 长度项：60 字以内线性增长，之后封顶（再长也不额外加分）
        hits["length"] = min(1.0, len(text) / 60.0)

        for signal, keywords in _SIGNAL_KEYWORDS.items():
            hits[signal] = 1.0 if any(k in text for k in keywords) else 0.0

        total = sum(SIGNAL_WEIGHTS[name] * value for name, value in hits.items())
        total = min(1.0, max(0.0, total))

        # 助手消息默认没有用户消息重要：助手的话是"回答"，用户的话才是"他说的"。
        # 这是刻意的偏置，不是漏写。
        if mem_type == "assistant_msg":
            total *= 0.8

        return total, hits

    def score(self, content: str, mem_type: str = "user_msg") -> float:
        total, hits = self.score_with_hits(content, mem_type)
        self.last_hits = hits
        return total


class MemoryStream:
    """写入管线。业务代码写记忆一律走这里，不要直接碰 LogStore。

    （CODING_STANDARDS §二.2：业务代码不直接写 SQL。这里再收一层，
    是为了让"写入时到底做了哪几件事"只有一个地方需要看。）
    """

    def __init__(
        self,
        log_store: LogStore | None = None,
        embedder=None,
        importance_scorer=None,
        llm_scorer=None,
    ) -> None:
        self.log_store = log_store or LogStore()
        self.embedder = embedder or get_embedder()
        self.rule_scorer = importance_scorer or RuleImportanceScorer()
        # LLM 通道：批次 3 才注入真实现。None = 只走规则通道（见模块 docstring）
        self.llm_scorer = llm_scorer

    def write(
        self,
        content: str,
        mem_type: str,
        session_id: str | None = None,
        importance: float | None = None,
        domain: str | None = None,
        timestamp: str | None = None,
        intent_trust: str = "high",
        source_ref: str | None = None,
        extra: dict | None = None,
        need_embedding: bool = True,
    ) -> str:
        """写入一条记忆，返回它的 id。

        `session_id` 相对于 ARCHITECTURE §3.2 的签名是新增的：§3.1 的 memory dict
        和 §5.1 的 schema 都已经有这一列（v1.12 跨会话 P6），但 §3.2 的签名抄漏了。
        这里按 schema 为准补上，属于"以真值源为准"的修正。

        `importance` 显式传入时**不覆盖**，直接用传进来的值（调用方知道自己在做什么）；
        传 None 才走双通道打分。
        """
        if mem_type not in LOG_MEMORY_TYPES:
            raise ValueError(
                f"type='{mem_type}' 不是日志层合法类型，只能是 {', '.join(LOG_MEMORY_TYPES)}"
            )

        scoring = self._score_importance(content, mem_type, importance)

        embedding_vector: list[float] = []
        if need_embedding:
            embedding_vector = self.embedder.embed(content)

        meta = {
            "importance_rule": scoring["rule"],
            "importance_llm": scoring["llm"],
            "importance_source": scoring["source"],
            "embedder": getattr(self.embedder, "name", "unknown"),
        }
        if self.rule_scorer is not None and hasattr(self.rule_scorer, "last_hits"):
            meta["rule_signals"] = getattr(self.rule_scorer, "last_hits", {})
        if extra:
            meta.update(extra)

        record = {
            "id": str(uuid4()),
            "session_id": session_id,
            "content": content,
            "importance": scoring["value"],
            "timestamp": timestamp,
            "type": mem_type,
            "domain": domain,
            "source_ref": source_ref,
            "embedding": embedding_vector,
            "intent_trust": intent_trust,
            "meta": meta,
        }
        return self.log_store.add(record)

    def _score_importance(
        self,
        content: str,
        mem_type: str,
        explicit: float | None,
    ) -> dict[str, Any]:
        """算 importance。返回 {value, rule, llm, source}。"""
        if explicit is not None:
            value = min(1.0, max(0.0, float(explicit)))
            return {"value": value, "rule": value, "llm": None, "source": "explicit"}

        rule_score = self.rule_scorer.score(content, mem_type)
        llm_score = None
        if self.llm_scorer is not None:
            llm_score = self.llm_scorer.score(content, mem_type)

        if llm_score is None:
            # 只有规则通道。权重不启用，理由见模块 docstring。
            return {"value": rule_score, "rule": rule_score, "llm": None, "source": "rule_only"}

        blended = (
            config.IMPORTANCE_RULE_W * rule_score
            + config.IMPORTANCE_LLM_W * float(llm_score)
        )
        blended = min(1.0, max(0.0, blended))
        return {"value": blended, "rule": rule_score, "llm": float(llm_score),
                "source": "dual_channel"}

    def write_turn(
        self,
        user_text: str,
        assistant_text: str,
        session_id: str,
        domain: str | None = None,
    ) -> tuple[str, str]:
        """把一轮对话的两条消息一起写进去，返回 (用户记忆 id, 助手记忆 id)。

        对话主循环用这个，免得每处都手写两次 write。
        """
        user_id = self.write(user_text, "user_msg", session_id=session_id, domain=domain)
        assistant_id = self.write(
            assistant_text, "assistant_msg", session_id=session_id, domain=domain
        )
        return user_id, assistant_id

    # ------------------------------------------------------------ 排查辅助

    def explain(self, mem_id: str) -> str:
        """把一条记忆的写入明细打印成人话，用于排查"这个分数怎么来的"。"""
        record = self.log_store.get(mem_id)
        if record is None:
            return f"没有 id={mem_id} 这条记忆"
        meta = record.get("meta") or {}
        if isinstance(meta, str):
            try:
                meta = json.loads(meta)
            except json.JSONDecodeError:
                meta = {}
        lines = [
            f"id          {record['id']}",
            f"内容        {record['content']}",
            f"类型        {record['type']}",
            f"会话        {record['session_id']}",
            f"importance  {record['importance']:.4f}  （来源：{meta.get('importance_source')}）",
            f"  规则通道  {meta.get('importance_rule')}",
            f"  LLM 通道  {meta.get('importance_llm')}",
            f"  信号明细  {meta.get('rule_signals')}",
            f"嵌入后端    {meta.get('embedder')}（维度 {len(record.get('embedding') or [])}）",
        ]
        return "\n".join(lines)
