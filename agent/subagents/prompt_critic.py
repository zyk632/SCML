"""提示词体检（确定性版，2026-11-01）。

## 为什么先做"确定性版"

`prompt_critic` 原设计是 LLM 子智能体：读几轮失败对话，产出候选改动。
但**在它之前必须先有指标** —— 否则 LLM 说的"最近追问太多"没有数字支撑，
人也无法判断它的建议值不值得采纳。

这个扫描**不调 LLM**，只用 `turn_trace` 里已经记下来的东西算五个数：

| 指标 | 怎么算 | 说明 |
|---|---|---|
| `probe_rate` | 回复以问句结尾的比例 | 实测出现过连续 6 轮"是 A 还是 B" |
| `avg_chars` | 回复平均字数 | 闲聊应该在 60 字以内 |
| `long_replies` | 超过 `LONG_REPLY_CHARS` 的条数 | 提示词没管住长度 |
| `echo_rate` | 回复里原样出现用户 ≥3 字短语的比例 | 复读机感 |
| `corrections` | 下一条用户消息是"纠正"的轮数 | 最直接的负反馈 |
| `errors` | 状态非 ok 的轮数 | 空回复/报错 |

输出里带**证据轮次**（trace_id），点开就能看那一轮当时发生了什么。
"""

from __future__ import annotations

from typing import Any

LONG_REPLY_CHARS = 180
ECHO_MIN_CHARS = 3

# 用户"纠正"的判据：宁可窄，不要宽（宽了会把普通讨论算成纠正）
_CORRECTION_MARKERS = (
    "太冷", "太蠢", "别这么", "不要这么", "你蠢", "离谱", "不对吧", "说人话",
    "太长了", "太短了", "别问", "别老问", "又这么问", "听不懂", "答非所问",
    "你在说什么", "谁问你了",
)

# 问句判据（和 im_adapter 的追问检测保持同一套直觉，但这里更宽：
# 只看"结尾是不是问句"，不判断意图）
_PROBE_TAILS = ("吗", "呢", "么", "还是", "咋", "啥", "什么", "怎么", "为什么", "多少")


def _is_probe(text: str) -> bool:
    clean = str(text or "").strip()
    if not clean:
        return False
    if clean.endswith(("?", "？")):
        return True
    tail = clean[-12:]
    return any(word in tail for word in _PROBE_TAILS)


def _longest_common(a: str, b: str) -> int:
    """最长公共子串长度（滚动数组，短句场景够用）。"""
    if not a or not b:
        return 0
    best = 0
    previous = [0] * (len(b) + 1)
    for char in a:
        current = [0] * (len(b) + 1)
        for index, other in enumerate(b, start=1):
            if char == other:
                current[index] = previous[index - 1] + 1
                if current[index] > best:
                    best = current[index]
        previous = current
    return best


def _echo(text: str, user_text: str, min_chars: int = ECHO_MIN_CHARS) -> bool:
    """回复是否**整句复述**了用户的话。

    ⚠️ 第一版用的是"回复里出现用户任意 3 字短语" —— 实测 34.8% 全是误报：
    中文里"碳基生物""谢安同款""白开水"这种**接住具体名词**是正常对话，
    不是复读机。真正难看的复读是"把用户那句话再说一遍"。

    所以改成：最长公共子串要够长，**且**占用户那句话的比例够高。
    """
    reply = "".join(str(text or "").split())
    user = "".join(str(user_text or "").split())
    if len(reply) < min_chars or len(user) < min_chars:
        return False
    common = _longest_common(reply, user)
    if common < max(min_chars + 3, 6):
        return False
    return common >= max(6, int(len(user) * 0.5))


def _correction(user_text: str) -> bool:
    text = str(user_text or "")
    return any(marker in text for marker in _CORRECTION_MARKERS)


def _tenant_names(tenant: str) -> list[str]:
    from store.paths import users_root

    if str(tenant) != "all":
        return [str(tenant)]
    if not users_root().is_dir():
        return []
    return [directory.name for directory in sorted(users_root().iterdir())
            if directory.is_dir() and (directory / "store.db").is_file()]


def prompt_critic_scan(tenant: str = "all", *, limit: int = 300,
                       days: int = 14) -> dict[str, Any]:
    """扫描最近若干轮的"人味"指标。只读；不调 LLM。"""
    from datetime import datetime, timedelta, timezone

    from store.paths import tenant_db
    from store.trace_store import TraceStore

    cutoff = (datetime.now(timezone.utc) - timedelta(days=int(days))).isoformat()

    totals = {
        "turns": 0, "probes": 0, "long_replies": 0, "echoes": 0,
        "corrections": 0, "errors": 0, "chars": 0,
    }
    per_tenant: dict[str, int] = {}
    evidence: dict[str, list[dict[str, Any]]] = {
        "probe": [], "long": [], "echo": [], "correction": [], "error": [],
    }

    for name in _tenant_names(tenant):
        try:
            store = TraceStore(tenant_db(name))
            rows = store.list_traces(limit=int(limit))
        except Exception:  # noqa: BLE001 —— 单个库坏了不影响整次体检
            continue
        rows = [row for row in rows if str(row.get("started_at") or "") >= cutoff]
        rows.sort(key=lambda row: str(row.get("started_at") or ""))
        per_tenant[name] = len(rows)
        totals["turns"] += len(rows)

        for index, row in enumerate(rows):
            reply = str(row.get("reply_text") or "")
            user_text = str(row.get("input_text") or "")
            totals["chars"] += len(reply)

            if _is_probe(reply):
                totals["probes"] += 1
                if len(evidence["probe"]) < 8:
                    evidence["probe"].append({
                        "tenant": name, "trace_id": row.get("trace_id"),
                        "reply": reply[-40:],
                    })
            if len(reply) > LONG_REPLY_CHARS:
                totals["long_replies"] += 1
                if len(evidence["long"]) < 8:
                    evidence["long"].append({
                        "tenant": name, "trace_id": row.get("trace_id"),
                        "chars": len(reply),
                    })
            if _echo(reply, user_text):
                totals["echoes"] += 1
                if len(evidence["echo"]) < 8:
                    evidence["echo"].append({
                        "tenant": name, "trace_id": row.get("trace_id"),
                        "reply": reply[:40],
                    })
            if str(row.get("status") or "ok") not in {"ok", "running"}:
                totals["errors"] += 1
                if len(evidence["error"]) < 8:
                    evidence["error"].append({
                        "tenant": name, "trace_id": row.get("trace_id"),
                        "status": row.get("status"), "stage": row.get("stage"),
                    })
            # 纠正：看下一条用户消息（同一租户里按时间排）
            if index + 1 < len(rows):
                next_user = str(rows[index + 1].get("input_text") or "")
                if _correction(next_user):
                    totals["corrections"] += 1
                    if len(evidence["correction"]) < 8:
                        evidence["correction"].append({
                            "tenant": name, "trace_id": row.get("trace_id"),
                            "user_said": next_user[:40],
                        })

    turns = max(1, totals["turns"])
    metrics = {
        "probe_rate": round(totals["probes"] / turns, 3),
        "avg_chars": round(totals["chars"] / turns, 1),
        "long_reply_rate": round(totals["long_replies"] / turns, 3),
        "echo_rate": round(totals["echoes"] / turns, 3),
        "correction_rate": round(totals["corrections"] / turns, 3),
        "error_rate": round(totals["errors"] / turns, 3),
    }

    # 简单判据（写死阈值，便于以后对比；不是"打分"，只标出值得看的地方）
    warnings = []
    if metrics["probe_rate"] > 0.4:
        warnings.append(f"追问比例 {metrics['probe_rate']:.0%}（建议 < 40%）")
    if metrics["avg_chars"] > 80:
        warnings.append(f"平均 {metrics['avg_chars']:.0f} 字（闲聊建议 < 80）")
    if metrics["long_reply_rate"] > 0.1:
        warnings.append(f"超长回复占 {metrics['long_reply_rate']:.0%}（>{LONG_REPLY_CHARS} 字）")
    if metrics["echo_rate"] > 0.25:
        warnings.append(f"复读用户原话占 {metrics['echo_rate']:.0%}（建议 < 25%）")
    if metrics["correction_rate"] > 0.05:
        warnings.append(f"被纠正 {totals['corrections']} 次（占 {metrics['correction_rate']:.0%}）")
    if metrics["error_rate"] > 0.02:
        warnings.append(f"异常轮 {totals['errors']} 次")

    return {
        "tenants": _tenant_names(tenant),
        "per_tenant": per_tenant,
        "window_days": int(days),
        "totals": totals,
        "metrics": metrics,
        "warnings": warnings,
        "evidence": evidence,
    }
