"""子智能体运行器 + 内置子智能体（2026-10-31）。

## 边界（写在最前面，比功能重要）

- **默认只读**：`scan` 类只读；`llm` 类也只在预算内调工具，工具本身受注册表限制；
- **不写库**：产出只进 `agent_run.output_json`，要改东西必须另走"候选 + 人审"；
- **有预算**：`max_rounds` / `max_calls` / `timeout_s`，超了状态就是 `budget_exceeded`；
- **停用不跑**：`enabled=0` 时直接 `skipped`，连 LLM 都不调。

## 第一个内置：`memory_auditor`（scan，零成本）

它回答的问题：**"我的记忆库里有哪些东西需要人看一眼？"**

- 重复卡（同一原理、摘要高度重合）；
- 疑似风格卡（在写"助手怎么说话"，见 `memory/persona_guard.py`）；
- 内容太短的卡（抽出来了但没信息量）；
- 长期没被用过的卡（`usage_count=0` 且创建超过 N 天）；
- 来源断链（`source_refs` 指向的 L0 已不存在）。

**不做**判断"哪张卡是对的"——那需要人（或后续的 LLM 子智能体 + 人审）。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import config
from agent.subagents.prompt_critic import prompt_critic_scan

# ---------------------------------------------------------------- 内置定义

BUILTIN: dict[str, dict[str, Any]] = {
    "memory_auditor": {
        "label": "记忆体检",
        "kind": "scan",
        "system_prompt": "",
        "tools": [],
        "max_rounds": 1,
        "max_calls": 0,
        "timeout_s": 120,
        "trigger": "manual",
    },
    "prompt_critic_llm": {
        "label": "提示词体检（LLM 候选）",
        "kind": "llm",
        "system_prompt": "见 prompt_critic_llm._SYSTEM（一次调用、严格 JSON、必须带证据）",
        "tools": [],
        "max_rounds": 1,
        "max_calls": 0,
        "timeout_s": 120,
        "trigger": "manual",
    },
    "prompt_critic": {
        # 2016-11-01：先做**确定性指标版**（不调 LLM），见 prompt_critic.py。
        # LLM 版（读几轮失败对话 → 产出候选改动）是 P3，等指标版用一阵再说。
        "label": "提示词体检（指标）",
        "kind": "scan",
        "system_prompt": "",
        "tools": [],
        "max_rounds": 1,
        "max_calls": 0,
        "timeout_s": 120,
        "trigger": "manual",
    },
}


def ensure_seeded(store: Any) -> list[str]:
    """API/ops 第一次用到时把内置定义补齐（幂等）。"""
    try:
        return seed_builtin(store)
    except Exception:  # noqa: BLE001 —— 登记失败不能影响页面
        return []


_SPEC_KEYS = ("label", "kind", "system_prompt", "tools", "max_rounds",
              "max_calls", "timeout_s", "trigger")


def seed_builtin(store: Any) -> list[str]:
    """把内置定义补进登记表（幂等；**不改变已有的 enabled 状态**）。

    ⚠️ 已存在的也要**按代码里的定义刷新**，否则改了实现（比如 prompt_critic
    从 llm 改成 scan）之后，老库里的旧定义会一直留着 —— 页面显示"LLM 循环"、
    实际跑的是扫描，对不上（2026-11-01 踩过）。
    """
    existing = {item["name"]: item for item in store.list_agents()}
    added: list[str] = []
    for name, spec in BUILTIN.items():
        if name not in existing:
            store.upsert(name=name, **spec, enabled=False)
            added.append(name)
            continue
        current = existing[name]
        changed = any(current.get(key) != spec.get(key) for key in _SPEC_KEYS)
        if changed:
            store.upsert(name=name, **spec, enabled=bool(current.get("enabled")))
    return added


# ---------------------------------------------------------------- 扫描实现

def _short(text: Any, limit: int = 120) -> str:
    clean = " ".join(str(text or "").split())
    return clean[:limit]


def _normalize(text: Any) -> str:
    """去掉标点/空白后比较（同一句话被两次总结，标点常有差异）。"""
    raw = "".join(str(text or "").split())
    return "".join(ch for ch in raw if ch.isalnum())


def _source_types(log_store: Any, refs: list[str]) -> list[str]:
    kinds = []
    for ref in refs or []:
        record = log_store.get(str(ref).split(":")[-1])
        if record:
            kinds.append(str(record.get("type") or ""))
    return kinds


def audit_memory(tenant: str = "default", *, stale_days: int = 30,
                 max_style_checks: int = 200) -> dict[str, Any]:
    """记忆体检（只读）。

    `tenant="all"` 时把所有会话库都扫一遍（控制台的"全部会话库"对应的就是它）。

    四类问题：
    1. `duplicate_cards`：同一原理 + 归一化后正文相同/高度重合；
    2. `style_cards_untagged`：正文在写"助手怎么说话"，但没打 `assistant_style` 标记
       （判定用 `persona_guard.should_flag_card`，会看来源是不是助手自己的话）；
    3. `too_short`：抽出来了但没信息量；
    4. `stale_provisional`：长期没被用过的假设卡。
    """
    from datetime import datetime, timedelta, timezone

    from memory.persona_guard import should_flag_card
    from store.condensed_store import CondensedStore
    from store.log_store import LogStore
    from store.paths import tenant_db, users_root

    if str(tenant) == "all":
        names = []
        if users_root().is_dir():
            for directory in sorted(users_root().iterdir()):
                if directory.is_dir() and (directory / "store.db").is_file():
                    names.append(directory.name)
    else:
        names = [str(tenant)]

    findings: list[dict[str, Any]] = []
    total_cards = 0
    per_tenant: dict[str, int] = {}
    checked_style = 0

    for name in names:
        db = tenant_db(name)
        try:
            cards = CondensedStore(db).list_all(include_rejected=True)
            log_store = LogStore(db)
        except Exception:  # noqa: BLE001 —— 单个库坏了不能拖垮整次体检
            continue
        total_cards += len(cards)
        per_tenant[name] = len(cards)

        # 1) 重复卡（归一化后同原理 + 正文相同）
        seen: dict[tuple[str, str], str] = {}
        duplicates = []
        for card in cards:
            principle = str(card.get("principle") or "")
            key = (principle, _normalize(card.get("summary"))[:60])
            if key[1] and key in seen:
                duplicates.append({"tenant": name, "keep": seen[key],
                                   "duplicate": str(card["id"]),
                                   "principle": principle,
                                   "summary": _short(card.get("summary"), 60)})
            else:
                seen[key] = str(card["id"])
        if duplicates:
            findings.append({"kind": "duplicate_cards", "tenant": name,
                             "count": len(duplicates), "items": duplicates[:20]})

        # 2) 未打标的风格卡（看正文 + 来源）
        style_cards = []
        for card in cards:
            if (card.get("meta") or {}).get("assistant_style"):
                continue
            if checked_style >= int(max_style_checks):
                break
            checked_style += 1
            kinds = _source_types(log_store, list(card.get("source_refs") or []))
            text = f"{card.get('summary') or ''} {card.get('principle') or ''}"
            if should_flag_card(str(card.get("domain") or ""), text, kinds):
                style_cards.append({"tenant": name, "id": str(card["id"]),
                                    "summary": _short(card.get("summary"), 80)})
        if style_cards:
            findings.append({"kind": "style_cards_untagged", "tenant": name,
                             "count": len(style_cards), "items": style_cards[:20]})

        # 3) 太短
        short_cards = [
            {"tenant": name, "id": str(card["id"]),
             "summary": _short(card.get("summary"), 40)}
            for card in cards if len(str(card.get("summary") or "")) < 20
        ]
        if short_cards:
            findings.append({"kind": "too_short", "tenant": name,
                             "count": len(short_cards), "items": short_cards[:20]})

        # 4) 长期没用的假设卡
        cutoff = (datetime.now(timezone.utc) - timedelta(days=int(stale_days))).isoformat()
        stale = [
            {"tenant": name, "id": str(card["id"]),
             "created_at": str(card.get("created_at") or ""),
             "summary": _short(card.get("summary"), 60)}
            for card in cards
            if int(card.get("usage_count") or 0) == 0
            and str(card.get("created_at") or "") < cutoff
            and str(card.get("status") or "") == "provisional"
        ]
        if stale:
            findings.append({"kind": "stale_provisional", "tenant": name,
                             "count": len(stale), "items": stale[:20]})

    return {
        "tenants": names,
        "cards": total_cards,
        "per_tenant": per_tenant,
        "findings": findings,
        "summary": {item["kind"]: item["count"] for item in findings},
    }


# ---------------------------------------------------------------- 运行器

def _current_rules(tenant: str) -> list[dict[str, Any]]:
    from store.log_store import LogStore
    from store.paths import tenant_db

    name = "default" if str(tenant) == "all" else str(tenant)
    try:
        rows = LogStore(tenant_db(name)).effective_standing_rules()
    except Exception:  # noqa: BLE001
        return []
    return [{"key": row.get("key"), "value": row.get("value"),
             "scope": row.get("scope")} for row in rows]


def _run_critic_llm(*, store: Any, run: dict[str, Any], tenant: str,
                    llm: Any = None, days: int = 14) -> dict[str, Any]:
    """LLM 版体检：先算指标（本地、免费），再让 LLM 看证据产出候选。"""
    from agent.subagents.prompt_critic import prompt_critic_scan
    from agent.subagents.prompt_critic_llm import run_prompt_critic_llm
    from store.candidate_store import CandidateStore

    report = prompt_critic_scan(tenant, limit=200, days=int(days))
    rules = _current_rules(tenant)
    outcome = run_prompt_critic_llm(
        report=report, rules=rules, candidate_store=CandidateStore(),
        run_id=run["run_id"], llm=llm,
    )
    if outcome.get("error"):
        return store.finish_run(run["run_id"], status="failed",
                                output=report, error=str(outcome["error"]))
    tokens = int(outcome.get("tokens") or 0)
    return store.finish_run(
        run["run_id"], status="ok",
        output={**report, **outcome},
        tokens=tokens, cost_note=str(outcome.get("cost_note") or ""),
    )


@dataclass
class RunResult:
    status: str = "ok"
    output: dict[str, Any] = field(default_factory=dict)
    tokens: int = 0
    cost_note: str = ""
    error: str = ""


def run_agent(name: str, *, store: Any, tenant: str = "default",
              trigger: str = "manual", llm: Any = None, days: int = 14,
              scanners: dict[str, Callable[..., dict]] | None = None) -> dict[str, Any]:
    """跑一次子智能体，返回运行记录。**永不抛异常**（失败记到 run 里）。"""
    agent = store.get(name)
    if agent is None:
        raise ValueError(f"没有这个子智能体：{name}")
    if not agent.get("enabled"):
        run = store.start_run(name, trigger=trigger, tenant=tenant)
        return store.finish_run(run["run_id"], status="skipped",
                                output={"reason": "未启用（enabled=0）"})

    run = store.start_run(name, trigger=trigger, tenant=tenant,
                          input_payload={"tenant": tenant})
    started = time.perf_counter()
    try:
        if agent["kind"] == "scan":
            table = scanners or {
                "memory_auditor": audit_memory,
                "prompt_critic": prompt_critic_scan,
            }
            scanner = table.get(name)
            if scanner is None:
                return store.finish_run(run["run_id"], status="failed",
                                        error=f"没有 {name} 的扫描实现")
            output = scanner(tenant=tenant)
            return store.finish_run(run["run_id"], status="ok", output=output,
                                    cost_note="确定性扫描，无 LLM 成本")
        if name == "prompt_critic_llm":
            return _run_critic_llm(store=store, run=run, tenant=tenant,
                                   llm=llm, days=days)
        return store.finish_run(
            run["run_id"], status="failed",
            error=f"{name} 是 llm 类，但没有对应的实现",
        )
    except Exception as exc:  # noqa: BLE001
        return store.finish_run(run["run_id"], status="failed",
                                error=f"{type(exc).__name__}: {exc}")
    finally:
        _ = time.perf_counter() - started
