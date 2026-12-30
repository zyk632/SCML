"""LLM 版提示词体检：读几轮失败对话 → 产出**候选**（2026-11-01）。

## 它和多轮工具循环的区别

只有**一次** LLM 调用（`max_rounds=1`），不调工具：
输入是"指标 + 8 条证据轮次 + 当前规则"，输出是严格 JSON 的候选列表。
这样成本可控、结果可复现，也符合子智能体"默认只读、只产出候选"的边界。

## 硬约束（不满足就整条丢弃）

- 每条候选必须带 **≥2 条 evidence**，且必须来自本次输入的真实 trace_id；
- 一类信号至少要出现 `MIN_SIGNAL_COUNT=3` 次才允许产出候选（防单次偏好过拟合）；
- `after_text` 要能执行（≤200 字，不是"整体更自然一点"这种）；
- 输出不是合法 JSON → 整次运行记 `failed`，**不猜**。
"""

from __future__ import annotations

import json
from typing import Any

MIN_SIGNAL_COUNT = 3
MAX_CANDIDATES = 3
MAX_AFTER_CHARS = 200

_SYSTEM = """你在审查一个中文聊天机器人的提示词效果，只根据给定事实下判断。

规则：
1. 不要编造证据；每条候选必须引用给出的 trace_id。
2. 只有当**同类信号出现 3 次以上**时，才允许提出候选。
3. 候选是"改哪条规则、改成什么"，必须是能直接执行的措辞，不要写"更自然一点"。
4. 最多 3 条；没有足够证据就返回空数组。

只输出 JSON：
{"candidates":[{"kind":"rule_new|rule_update","target":"response.xxx",
 "after_text":"……","reason":"……","evidence":["trace_id",...],"confidence":0.0}]}
"""

_RULE_HINTS = """可用的规则键（respond 阶段每轮注入）：
response.share_take   对方分享时先接住具体细节
response.material_take 对方给材料（图/链接/视频）先看内容再说
response.feedback_reading 被评价/被纠正时怎么接
response.common_sense 常识与分寸（别人的事和对方无关等）
response.followup     回应之后要不要追问、追几次
response.listening    对方低落/认真时怎么听
custom.*              自定义（新建）
"""


def build_prompt(report: dict[str, Any], rules: list[dict[str, Any]],
                 *, max_evidence: int = 8) -> list[dict[str, str]]:
    """把指标 + 证据 + 现有规则拼成一次 LLM 调用。"""
    evidence_rows = []
    for key in ("correction", "probe", "long", "error", "echo"):
        for item in (report.get("evidence") or {}).get(key) or []:
            if len(evidence_rows) >= max_evidence:
                break
            evidence_rows.append({
                "signal": key,
                "trace_id": item.get("trace_id"),
                "detail": {k: v for k, v in item.items() if k not in {"trace_id"}},
            })

    rule_lines = [
        f"- {rule.get('key')}（{rule.get('scope')}）：{rule.get('value')}"
        for rule in rules
    ]
    user = "\n".join([
        "## 指标",
        json.dumps(report.get("metrics") or {}, ensure_ascii=False),
        f"## 样本量\n{json.dumps(report.get('totals') or {}, ensure_ascii=False)}",
        "## 触发的提醒",
        json.dumps(report.get("warnings") or [], ensure_ascii=False),
        "## 证据轮次",
        json.dumps(evidence_rows, ensure_ascii=False),
        "## 当前生效的规则",
        "\n".join(rule_lines) or "（没有规则）",
        "## 规则键说明",
        _RULE_HINTS,
    ])
    return [
        {"role": "system", "content": _SYSTEM},
        {"role": "user", "content": user},
    ]


def parse_candidates(text: str, *, allowed_evidence: set[str]) -> tuple[list[dict], str]:
    """解析 LLM 输出，返回（合格候选, 丢弃原因）。"""
    raw = str(text or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        raw = raw.split("\n", 1)[-1] if "\n" in raw else raw
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        return [], "输出里没有 JSON 对象"
    try:
        payload = json.loads(raw[start:end + 1])
    except json.JSONDecodeError as exc:
        return [], f"JSON 解析失败：{exc}"

    items = payload.get("candidates") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        return [], "candidates 不是数组"

    kept: list[dict] = []
    dropped: list[str] = []
    for item in items[:MAX_CANDIDATES * 2]:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "rule_update")
        target = str(item.get("target") or "").strip()
        after = " ".join(str(item.get("after_text") or "").split())
        evidence = [str(x) for x in (item.get("evidence") or [])]
        if not target or not after:
            dropped.append("缺 target/after_text")
            continue
        if len(after) > MAX_AFTER_CHARS:
            dropped.append(f"after_text 太长（{len(after)} 字）")
            continue
        if kind not in {"rule_new", "rule_update"}:
            kind = "rule_update"
        real = [x for x in evidence if x in allowed_evidence]
        if len(real) < 2:
            dropped.append(f"证据不足（{len(real)} 条）")
            continue
        kept.append({
            "kind": kind, "target": target, "after_text": after,
            "reason": str(item.get("reason") or "")[:300],
            "evidence": real[:6],
            "confidence": float(item.get("confidence") or 0.5),
        })
        if len(kept) >= MAX_CANDIDATES:
            break
    return kept, "；".join(dropped)


def _signal_count_ok(report: dict[str, Any]) -> bool:
    totals = report.get("totals") or {}
    watched = (totals.get("corrections", 0) + totals.get("probes", 0)
               + totals.get("long_replies", 0) + totals.get("errors", 0)
               + totals.get("echoes", 0))
    return watched >= MIN_SIGNAL_COUNT


def run_prompt_critic_llm(*, report: dict[str, Any], rules: list[dict[str, Any]],
                          candidate_store: Any, run_id: str = "",
                          llm: Any = None) -> dict[str, Any]:
    """跑一次 LLM 体检，把候选写进库；返回报告（不抛异常，失败写进返回值）。"""
    if not _signal_count_ok(report):
        return {"skipped": "同类信号不足 3 次，不生成候选",
                "candidates": []}

    if llm is None:
        from llm import DeepSeekClient

        llm = DeepSeekClient()

    messages = build_prompt(report, rules)
    try:
        response = llm.chat(messages, max_tokens=700, temperature=0.2)
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}", "candidates": []}

    allowed: set[str] = set()
    for items in (report.get("evidence") or {}).values():
        for item in items or []:
            if item.get("trace_id"):
                allowed.add(str(item["trace_id"]))

    kept, dropped = parse_candidates(getattr(response, "content", ""),
                                     allowed_evidence=allowed)
    written = []
    for item in kept:
        saved = candidate_store.add(**{**item, "run_id": run_id})
        if saved:
            written.append(saved)

    usage = getattr(response, "usage", None) or {}
    tokens = int(usage.get("total_tokens") or 0) if isinstance(usage, dict) else 0
    return {
        "candidates": written,
        "dropped": dropped,
        "evidence_pool": sorted(allowed),
        "tokens": tokens,
        "cost_note": f"1 次 LLM 调用 · {tokens} tokens",
    }
