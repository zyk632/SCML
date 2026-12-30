"""统一的写操作执行器（2026-10-27）。

## 为什么要有这一个入口

管理页面要做的事有一半是"**改东西**"：停服一个人、改一条参数、改人格、合并线、清理 trace。
如果每个按钮自己拼命令、自己写库、自己写 `.env`，会出现三类事故：

1. **重复执行**：手抖点两下，停服记录写两条、合并执行两遍；
2. **抢锁**：页面在另一个进程里直连 SQLite，和跑着的服务抢写锁
   （这条踩过：一次全表回填把多进程测试卡了 600 秒）；
3. **说不清**：出了问题查不到"谁在什么时候改了什么、原来是什么"。

所以：**所有写操作都走这里** —— 统一校验、统一串行、统一台账、统一审计。

## 三个硬约束（Kimi 的 16.1）

- 命令只能来自**白名单**（handler 注册表），参数用数组传，**禁止 shell**；
- 同一时刻只有**一个**写操作在跑（跨进程文件锁），排队等不到就明确报"执行器繁忙"；
- 危险操作默认 **dry-run**：先告诉你"会动哪些对象"，人确认后才真做。

## 和业务服务的写锁关系（16.2）

这个执行器只解决"管理操作彼此串行"，**不解决**"管理操作 vs 正在跑的业务服务"。
所以每个 handler 必须在 `lock_scope` 里声明它属于哪一类：

- `"online"`：短事务、可在线执行（有 `busy_timeout` 与重试上限）；
- `"offline"`：必须服务已停（比如全表回填、VACUUM）——执行前会检查，没停就拒绝；
- `"service"`：通过业务服务自己的控制入口（`service_ctl.py`），不碰库。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import config
from store.ops_store import (
    OpsStore,
    STATUS_CANCELLED,
    STATUS_FAILED,
    STATUS_INTERRUPTED,
    STATUS_OK,
    STATUS_RUNNING,
    STATUS_TIMEOUT,
    STATUS_WAITING,
)

ROOT = Path(__file__).resolve().parent.parent
LOCK_TTL_S = 120.0        # 锁超过这么久没释放 → 认为是上次崩溃留下的
LOCK_WAIT_S = 30.0        # 排队等锁的上限


def ops_db_path() -> Path:
    from store.paths import ops_db

    return ops_db()


def lock_path() -> Path:
    from store.paths import ops_lock

    return ops_lock()


@dataclass
class Handler:
    """一个可执行的写操作。

    `dry_run` 返回"会发生什么"（给页面预览用），不产生副作用。
    """

    name: str
    label: str
    run: Callable[[dict[str, Any]], dict[str, Any]]
    requires: tuple[str, ...] = ()
    dry_run: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    danger: bool = False
    long: bool = False
    lock_scope: str = "online"     # online / offline / service
    notes: str = field(default="", repr=False)


# ---------------------------------------------------------------- 参数校验

def _fingerprint(op_type: str, payload: dict[str, Any], target: str = "") -> str:
    """这次"要做什么"的指纹（含参数与目标，不含时间）。

    用途：dry-run 时算一次，确认时必须对得上 —— 否则就是"看的是 A，执行的是 B"。
    """
    import hashlib
    import json

    blob = json.dumps(
        {"type": str(op_type), "payload": payload, "target": str(target or "")},
        ensure_ascii=False, sort_keys=True, default=str,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]


def _result_fingerprint(preview: Any) -> str:
    """预览结果的指纹：确认时重跑一次预览，结果不同说明目标状态变了。"""
    import hashlib
    import json

    blob = json.dumps(preview, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]


def _check_payload(handler: Handler, payload: dict[str, Any]) -> None:
    missing = [name for name in handler.requires if not str(payload.get(name) or "").strip()]
    if missing:
        raise ValueError(f"{handler.name} 缺少参数：{', '.join(missing)}")
    for key, value in payload.items():
        if isinstance(value, (dict, list, tuple)):
            raise ValueError(f"参数 {key} 只能是标量（字符串/数字/布尔）")


# ---------------------------------------------------------------- 具体 handler

def _mute_add(payload: dict[str, Any]) -> dict[str, Any]:
    from service import mute as mute_mod

    chat_id = str(payload["chat_id"])
    entry = mute_mod.mute(
        chat_id,
        reason=str(payload.get("reason") or ""),
        until=(str(payload["until"]) if payload.get("until") else None),
    )
    return {"chat_id": chat_id, "entry": entry}


def _mute_add_preview(payload: dict[str, Any]) -> dict[str, Any]:
    from service import mute as mute_mod

    chat_id = str(payload["chat_id"])
    return {
        "chat_id": chat_id,
        "currently_muted": mute_mod.is_muted(chat_id),
        "effect": "该会话之后的消息会被直接丢弃（连“我在听”都不回），别人不受影响",
    }


def _mute_remove(payload: dict[str, Any]) -> dict[str, Any]:
    from service import mute as mute_mod

    chat_id = str(payload["chat_id"])
    return {"chat_id": chat_id, "removed": mute_mod.unmute(chat_id)}


def _mute_remove_preview(payload: dict[str, Any]) -> dict[str, Any]:
    from service import mute as mute_mod

    chat_id = str(payload["chat_id"])
    return {"chat_id": chat_id, "currently_muted": mute_mod.is_muted(chat_id)}


def _user_update(field: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def _run(payload: dict[str, Any]) -> dict[str, Any]:
        from store.user_registry import UserRegistry

        registry = UserRegistry()
        row = registry.find(str(payload["user"]))
        if row is None:
            raise ValueError(f"没有这个用户：{payload['user']}")
        before = {field: row.get(field) or ""}
        updated = registry.update(str(row["chat_id"]), **{field: str(payload.get("value") or "")})
        return {
            "user_no": int(updated["user_no"]),
            "chat_id": updated["chat_id"],
            "before": before,
            "after": {field: updated.get(field) or ""},
        }

    return _run


def _user_update_preview(field: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def _preview(payload: dict[str, Any]) -> dict[str, Any]:
        from store.user_registry import UserRegistry

        row = UserRegistry().find(str(payload["user"]))
        if row is None:
            raise ValueError(f"没有这个用户：{payload['user']}")
        return {
            "user_no": int(row["user_no"]),
            "field": field,
            "before": row.get(field) or "",
            "after": str(payload.get("value") or ""),
        }

    return _preview


def _trace_cleanup(payload: dict[str, Any]) -> dict[str, Any]:
    from store.trace_store import TraceStore

    days = payload.get("keep_days")
    keep = int(days) if days not in (None, "") else int(config.TURN_TRACE_KEEP_DAYS)
    db = path_for_tenant(str(payload.get("tenant") or "default"))
    return {"keep_days": keep, **TraceStore(db).cleanup(keep_days=keep)}


def path_for_tenant(name: str) -> Path:
    from store.paths import tenant_db

    return tenant_db(name)


def _profile_row(payload: dict[str, Any]) -> tuple[str, str, str, str]:
    """把 payload 归一成（scope, owner, section, key）。"""
    from store.profile_store import user_owner

    scope = str(payload.get("scope") or "user")
    if scope == "global":
        owner = ""
    elif scope == "thread":
        owner = str(payload.get("thread_id") or "")
        if not owner:
            raise ValueError("scope=thread 时必须给 thread_id")
    else:
        # 画像在全局 admin.db 里，按 **U003** 这种序号存（和用户登记表同一个号），
        # 不是按 chat_id；所以这里必须归一成 owner。
        owner = user_owner(str(payload.get("user") or ""))
        if not owner:
            raise ValueError("必须给 user（U003 或完整 chat_id）")
    section = str(payload.get("section") or "")
    key = str(payload.get("key") or "")
    if not section or not key:
        raise ValueError("必须给 section 和 key")
    return scope, owner, section, key


def _profile_set(payload: dict[str, Any]) -> dict[str, Any]:
    from store.profile_store import ProfileStore

    scope, owner, section, key = _profile_row(payload)
    store = ProfileStore()
    before = store.get_row(scope, owner, section, key)
    after = store.set(
        scope=scope, owner=owner, section=section, key=key,
        value=str(payload.get("value") or ""), source="human", locked=True,
        source_refs=str(payload.get("source_refs") or ""),
    )
    return {
        "scope": scope, "owner": owner, "section": section, "key": key,
        "before": ({"value": before["value"], "source": before["source"]} if before else None),
        "after": {"value": after["value"], "source": after["source"],
                  "locked": bool(after["locked"])},
    }


def _profile_set_preview(payload: dict[str, Any]) -> dict[str, Any]:
    from store.profile_store import ProfileStore

    scope, owner, section, key = _profile_row(payload)
    store = ProfileStore()
    before = store.get_row(scope, owner, section, key)
    return {
        "scope": scope, "owner": owner, "section": section, "key": key,
        "current": before["value"] if before else None,
        "new": str(payload.get("value") or ""),
        "effect": "会写进这个人下一轮的 system prompt（画像块，人格之后、记忆之前）",
    }


def _profile_remove(payload: dict[str, Any]) -> dict[str, Any]:
    from store.profile_store import ProfileStore

    scope, owner, section, key = _profile_row(payload)
    removed = ProfileStore().remove(scope=scope, owner=owner, section=section, key=key)
    return {"scope": scope, "owner": owner, "section": section, "key": key,
            "removed": removed}


def _profile_remove_preview(payload: dict[str, Any]) -> dict[str, Any]:
    from store.profile_store import ProfileStore

    scope, owner, section, key = _profile_row(payload)
    row = ProfileStore().get_row(scope, owner, section, key)
    return {
        "scope": scope, "owner": owner, "section": section, "key": key,
        "exists": row is not None,
        "current": row["value"] if row else None,
        "effect": "删掉这一层；如果上层（global/user）也有同名项，会**重新继承**它",
    }


def _agent_store():
    from agent.subagents import ensure_seeded
    from store.agent_store import AgentStore

    store = AgentStore()
    ensure_seeded(store)
    return store


def _agent_set(payload: dict[str, Any]) -> dict[str, Any]:
    """开关子智能体 / 改预算。**不触发运行**。"""
    store = _agent_store()
    name = str(payload.get("name") or "")
    if not name:
        raise ValueError("必须给 name")
    before = store.get(name)
    if before is None:
        raise ValueError(f"没有这个子智能体：{name}")
    if "enabled" in payload:
        store.set_enabled(name, bool(payload.get("enabled")))
    budgets = {key: payload[key] for key in ("max_rounds", "max_calls", "timeout_s")
               if key in payload}
    if budgets:
        store.upsert(
            name=name, label=before["label"], kind=before["kind"],
            system_prompt=before["system_prompt"], tools=before["tools"],
            max_rounds=int(budgets.get("max_rounds", before["max_rounds"])),
            max_calls=int(budgets.get("max_calls", before["max_calls"])),
            timeout_s=int(budgets.get("timeout_s", before["timeout_s"])),
            enabled=bool(payload.get("enabled", before["enabled"])),
            trigger=before["trigger"],
        )
    after = store.get(name)
    return {"name": name, "before": before, "after": after}


def _agent_set_preview(payload: dict[str, Any]) -> dict[str, Any]:
    store = _agent_store()
    name = str(payload.get("name") or "")
    before = store.get(name)
    return {
        "name": name,
        "current": before,
        "will_enable": bool(payload.get("enabled", (before or {}).get("enabled"))),
        "effect": "启用后可在控制台手动触发一次运行；它只产出报告/候选，不直接改记忆或提示词",
    }


def _agent_run(payload: dict[str, Any]) -> dict[str, Any]:
    """手动触发一次运行（写操作：会花时间/可能花 token，所以走审计）。"""
    from agent.subagents import run_agent

    store = _agent_store()
    name = str(payload.get("name") or "")
    tenant = str(payload.get("tenant") or "default")
    if not name:
        raise ValueError("必须给 name")
    run = run_agent(name, store=store, tenant=tenant, trigger="manual")
    if run["status"] == "skipped":
        raise ValueError(f"{name} 未启用（先在控制台打开）")
    return {"run_id": run["run_id"], "status": run["status"],
            "output": run["output"], "error": run["error"],
            "cost_note": run["cost_note"]}


def _rule_target(payload: dict[str, Any], *, require_value: bool = True) -> tuple[str, str, str, str]:
    """归一成（scope, owner, key, value）。"""
    import hashlib

    from store.profile_store import user_owner

    scope = str(payload.get("scope") or "user")
    if scope == "global":
        owner = ""
    elif scope == "thread":
        owner = str(payload.get("thread_id") or "")
        if not owner:
            raise ValueError("scope=thread 时必须给 thread_id")
    else:
        # ⚠️ user 层 owner 用 `""`：**每个 chat 一个独立库**，库里只有一个人。
        #    填 `U003` 会让 `effective_standing_rules()`（按 owner="" 合并）看不见它 —— 踩过。
        #    `user` 参数仍然校验，防止"不知道给谁加"。
        if payload.get("user"):
            user_owner(str(payload.get("user")))
        owner = ""
    key = str(payload.get("key") or "").strip()
    value = str(payload.get("value") or "").strip()
    if not key:
        if not value:
            raise ValueError("key 和 value 至少要有一个")
        # 自动 key：同一段文字永远得到同一个 key，重复添加就是覆盖而不是堆两条
        key = "custom." + hashlib.sha1(value.encode("utf-8")).hexdigest()[:10]
    if require_value and not value:
        raise ValueError("value 不能为空（停用请用 rule.disable）")
    return scope, owner, key, value


def _rule_db(payload: dict[str, Any]):
    from store.log_store import LogStore
    from store.paths import tenant_db

    tenant = str(payload.get("tenant") or "default")
    return LogStore(tenant_db(tenant))


def _proactive_store():
    from store.proactive_store import ProactiveStore

    return ProactiveStore()


def _proactive_set(payload: dict[str, Any]) -> dict[str, Any]:
    """改主动消息的配置（字段级，global 或 user 覆盖）。"""
    store = _proactive_store()
    key = str(payload.get("key") or "")
    if not key:
        raise ValueError("必须给 key")
    changed = store.set_config(
        key, str(payload.get("value") if payload.get("value") is not None else ""),
        scope=str(payload.get("scope") or "global"),
        owner_id=str(payload.get("owner") or ""),
    )
    return {"changed": changed,
            "resolved": store.raw_config(owner_id=str(payload.get("owner") or ""))[key]}


def _proactive_preview(payload: dict[str, Any]) -> dict[str, Any]:
    from store.proactive_store import DEFAULTS

    store = _proactive_store()
    key = str(payload.get("key") or "")
    if key not in DEFAULTS:
        raise ValueError(f"未知配置项：{key}")
    current = store.raw_config(owner_id=str(payload.get("owner") or ""))[key]
    return {
        "key": key, "current": current,
        "will_become": str(payload.get("value") if payload.get("value") is not None else ""),
        "effect": "下一句用户消息起按新配置排期；已经排好的不会改（可用 proactive.cancel 取消）",
    }


def _proactive_reset(payload: dict[str, Any]) -> dict[str, Any]:
    """恢复继承：删掉 user/global 上这个 key 的覆盖。"""
    store = _proactive_store()
    key = str(payload.get("key") or "")
    scope = str(payload.get("scope") or "user")
    owner = str(payload.get("owner") or "")
    removed = store.clear_config(key, scope=scope, owner_id=owner)
    return {"key": key, "scope": scope, "removed": removed,
            "resolved": store.raw_config(owner_id=owner)[key]}


def _proactive_preview_message(payload: dict[str, Any]) -> dict[str, Any]:
    """生成一条主动消息给你看，**不发送**。"""
    import random

    from agent.proactive_text import compose
    from service.tenants import tenant_name
    from store.paths import tenant_db
    from store.proactive_store import ProactiveStore

    chat_id = str(payload.get("chat_id") or "")
    if not chat_id:
        raise ValueError("必须给 chat_id")
    store = ProactiveStore()
    text = compose(chat_id=chat_id, db_path=tenant_db(tenant_name(chat_id)),
                   store=store, rng=random.Random())
    return {"chat_id": chat_id, "text": text,
            "would_send": bool(text),
            "note": "这是预览，没有发出去" if text else "现在没有合适的线索（真跑起来这一次不会发）"}


def _proactive_cancel(payload: dict[str, Any]) -> dict[str, Any]:
    """取消某个会话当前的排期（用户"别主动找我"时用）。"""
    store = _proactive_store()
    chat_id = str(payload.get("chat_id") or "")
    if not chat_id:
        raise ValueError("必须给 chat_id")
    before = store.get_state(chat_id)
    store.update_state(chat_id, next_due_at="", note="已取消排期")
    store.log_event(chat_id, "cancelled", {"by": str(payload.get("by") or "human")})
    return {"chat_id": chat_id, "before": before, "after": store.get_state(chat_id)}


def _proactive_pause(payload: dict[str, Any]) -> dict[str, Any]:
    """暂停到某个时刻（空 = 恢复）。"""
    store = _proactive_store()
    chat_id = str(payload.get("chat_id") or "")
    if not chat_id:
        raise ValueError("必须给 chat_id")
    until = str(payload.get("until") or "")
    store.update_state(chat_id, paused_until=until, next_due_at="")
    store.log_event(chat_id, "paused" if until else "resumed", {"until": until})
    return {"chat_id": chat_id, "paused_until": until}


def _candidate_store():
    from store.candidate_store import CandidateStore

    return CandidateStore()


def _candidate_accept(payload: dict[str, Any]) -> dict[str, Any]:
    """接受一条候选：**在这里**才真正写规则（候选本身只读）。"""
    store = _candidate_store()
    candidate_id = str(payload.get("candidate_id") or "")
    candidate = store.get(candidate_id)
    if candidate is None:
        raise ValueError(f"没有这条候选：{candidate_id}")
    if candidate["status"] != "pending":
        raise ValueError(f"这条候选已经 {candidate['status']}，不能重复审")
    target = str(payload.get("target") or candidate["target"])
    rule_payload = {
        "key": target,
        "value": str(payload.get("value") or candidate["after_text"]),
        "scope": "user",
        "user": str(payload.get("user") or ""),
        "tenant": str(payload.get("tenant") or "default"),
        "priority": int(payload.get("priority") or 80),
    }
    applied = _rule_add(rule_payload)
    reviewed = store.review(candidate_id, accept=True,
                            reviewed_by=str(payload.get("reviewed_by") or "human"),
                            note=str(payload.get("note") or ""))
    return {"candidate": reviewed, "applied": applied}


def _candidate_accept_preview(payload: dict[str, Any]) -> dict[str, Any]:
    store = _candidate_store()
    candidate = store.get(str(payload.get("candidate_id") or ""))
    return {
        "candidate": candidate,
        "effect": "接受后会写成**这个用户**的常驻规则（下一轮生效），并在台账留 before/after",
        "reversible": "可以再用 rule.disable 停用；规则不会被物理删除",
    }


def _candidate_reject(payload: dict[str, Any]) -> dict[str, Any]:
    """拒绝也是数据（§34.3：分歧积累到一定数量才调规则）。"""
    store = _candidate_store()
    candidate_id = str(payload.get("candidate_id") or "")
    if store.get(candidate_id) is None:
        raise ValueError(f"没有这条候选：{candidate_id}")
    reviewed = store.review(candidate_id, accept=False,
                            reviewed_by=str(payload.get("reviewed_by") or "human"),
                            note=str(payload.get("note") or ""))
    return {"candidate": reviewed}


def _rule_add(payload: dict[str, Any]) -> dict[str, Any]:
    scope, owner, key, value = _rule_target(payload)
    store = _rule_db(payload)
    before = [r for r in store.list_all_standing_rules(include_inactive=True)
              if r["key"] == key and r["scope"] == scope and r["owner_id"] == owner]
    store.put_standing_rule(key, value, scope=scope, owner_id=owner,
                            priority=int(payload.get("priority") or 80))
    after = [r for r in store.list_all_standing_rules(include_inactive=True)
             if r["key"] == key and r["scope"] == scope and r["owner_id"] == owner]
    return {"key": key, "scope": scope, "owner": owner, "value": value,
            "before": before, "after": after}


def _rule_add_preview(payload: dict[str, Any]) -> dict[str, Any]:
    scope, owner, key, value = _rule_target(payload)
    store = _rule_db(payload)
    existing = [r for r in store.list_all_standing_rules(include_inactive=True)
                if r["key"] == key and r["scope"] == scope and r["owner_id"] == owner]
    return {
        "key": key, "scope": scope, "owner": owner, "value": value,
        "existing": existing,
        "effect": "下一轮对话就生效（常驻规则每轮注入，不用重启）",
    }


def _rule_disable(payload: dict[str, Any]) -> dict[str, Any]:
    scope, owner, key, _ = _rule_target(payload, require_value=False)
    store = _rule_db(payload)
    changed = store.deactivate_standing_rule(key, scope=scope, owner_id=owner)
    return {"key": key, "scope": scope, "owner": owner, "disabled": changed}


def _rule_restore(payload: dict[str, Any]) -> dict[str, Any]:
    scope, owner, key, _ = _rule_target(payload, require_value=False)
    store = _rule_db(payload)
    with store._cursor() as conn:  # noqa: SLF001 —— 恢复没有现成方法，直接改状态
        cur = conn.execute(
            """UPDATE standing_rule SET status = 'active', updated_at = ?
               WHERE scope = ? AND owner_id = ? AND key = ?""",
            (__import__("datetime").datetime.now(
                __import__("datetime").timezone.utc).isoformat(),
             scope, owner, key),
        )
        changed = cur.rowcount > 0
    return {"key": key, "scope": scope, "owner": owner, "restored": changed}


def _tool_target(payload: dict[str, Any]) -> tuple[str, str, str]:
    """把 payload 归一成（scope, owner, tool）。"""
    from store.profile_store import user_owner

    scope = str(payload.get("scope") or "user")
    if scope == "global":
        owner = ""
    elif scope == "thread":
        owner = str(payload.get("thread_id") or "")
        if not owner:
            raise ValueError("scope=thread 时必须给 thread_id")
    else:
        owner = user_owner(str(payload.get("user") or ""))
        if not owner:
            raise ValueError("必须给 user（U003 或完整 chat_id）")
    tool = str(payload.get("tool") or "")
    if not tool:
        raise ValueError("必须给 tool（如 web_search / web_fetch）")
    return scope, owner, tool


def _tool_set(payload: dict[str, Any]) -> dict[str, Any]:
    from store.tool_store import ToolStore

    scope, owner, tool = _tool_target(payload)
    store = ToolStore()
    before = store.get_row(scope, owner, tool)
    config = payload.get("config") if isinstance(payload.get("config"), dict) else {}
    after = store.set(scope=scope, owner=owner, tool=tool,
                      enabled=bool(payload.get("enabled")),
                      config=config, note=str(payload.get("note") or ""))
    return {"tool": tool, "scope": scope, "owner": owner,
            "before": before, "after": after}


def _tool_set_preview(payload: dict[str, Any]) -> dict[str, Any]:
    from store.tool_store import ToolStore

    scope, owner, tool = _tool_target(payload)
    before = ToolStore().get_row(scope, owner, tool)
    return {
        "tool": tool, "scope": scope, "owner": owner,
        "current": before,
        "will_enable": bool(payload.get("enabled")),
        "effect": "下一轮对话就按这个开关决定模型能不能调它（无需重启）",
    }


def _tool_remove(payload: dict[str, Any]) -> dict[str, Any]:
    from store.tool_store import ToolStore

    scope, owner, tool = _tool_target(payload)
    removed = ToolStore().remove(scope=scope, owner=owner, tool=tool)
    return {"tool": tool, "scope": scope, "owner": owner,
            "removed": removed, "effect": "回到继承上层"}


def _mcp_upsert(payload: dict[str, Any]) -> dict[str, Any]:
    from store.tool_store import ToolStore

    return {"server": ToolStore().upsert_mcp(
        name=str(payload.get("name") or ""),
        label=str(payload.get("label") or ""),
        transport=str(payload.get("transport") or "stdio"),
        command=str(payload.get("command") or ""),
        args=[str(item) for item in (payload.get("args") or [])],
        url=str(payload.get("url") or ""),
        enabled=bool(payload.get("enabled")),
        note=str(payload.get("note") or ""),
    )}


def _mcp_remove(payload: dict[str, Any]) -> dict[str, Any]:
    from store.tool_store import ToolStore

    name = str(payload.get("name") or "")
    if not name:
        raise ValueError("必须给 name")
    return {"name": name, "removed": ToolStore().remove_mcp(name)}


def _service_command(command: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def _run(payload: dict[str, Any]) -> dict[str, Any]:
        argv = [sys.executable, str(ROOT / "tools" / "service_ctl.py"), command, "--json"]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        result = subprocess.run(
            argv, cwd=str(ROOT), capture_output=True, timeout=120,
            creationflags=flags,
        )
        out = (result.stdout or b"").decode("utf-8", "replace")
        err = (result.stderr or b"").decode("utf-8", "replace")
        payload_out: Any = {}
        for line in reversed(out.strip().splitlines()):
            try:
                payload_out = json.loads(line)
                break
            except json.JSONDecodeError:
                continue
        return {
            "command": command,
            "exit_code": int(result.returncode),
            "output": payload_out,
            "stderr_tail": err[-400:],
        }

    return _run


# ---------------------------------------------------------------- LLM Key 管理


def _llm_key_add(payload: dict[str, Any]) -> dict[str, Any]:
    from store.key_store import KeyStore

    row = KeyStore().add(
        label=str(payload["label"]),
        key=str(payload["key"]),
        provider=str(payload.get("provider") or "deepseek"),
        base_url=str(payload.get("base_url") or ""),
        note=str(payload.get("note") or ""),
        activate=bool(payload.get("activate", True)),
    )
    return {"key_id": row["key_id"], "label": row["label"],
            "masked": row["masked"], "active": row["active"]}


def _llm_key_add_preview(payload: dict[str, Any]) -> dict[str, Any]:
    from store.key_store import KeyStore

    current = KeyStore().active()
    return {
        "label": str(payload.get("label") or ""),
        "provider": str(payload.get("provider") or "deepseek"),
        "will_activate": not current,
        "currently_active": current or None,
        "effect": "新增一个 Key；当前没有激活 Key 时会自动设为激活",
    }


def _llm_key_switch(payload: dict[str, Any]) -> dict[str, Any]:
    from store.key_store import KeyStore

    return KeyStore().switch(str(payload["key_id"]))


def _llm_key_switch_preview(payload: dict[str, Any]) -> dict[str, Any]:
    from store.key_store import KeyStore

    store = KeyStore()
    target = store.get(str(payload["key_id"]))
    if not target:
        raise ValueError(f"没有这个 Key：{payload.get('key_id')}")
    current = store.active()
    return {
        "target": target,
        "currently_active": current or None,
        "effect": "切换后**新创建的 LLM 客户端**立刻用新 Key；已在处理中的轮次仍用旧 Key",
    }


def _llm_key_remove(payload: dict[str, Any]) -> dict[str, Any]:
    from store.key_store import KeyStore

    return KeyStore().remove(str(payload["key_id"]))


def _llm_key_remove_preview(payload: dict[str, Any]) -> dict[str, Any]:
    from store.key_store import KeyStore

    store = KeyStore()
    target = store.get(str(payload["key_id"]))
    if not target:
        raise ValueError(f"没有这个 Key：{payload.get('key_id')}")
    current = store.active()
    return {
        "target": target,
        "is_active": bool(target["active"]),
        "currently_active": current or None,
        "effect": "删除后不可恢复；如果删的是激活 Key，会自动激活最近一个剩余 Key",
    }


def handlers() -> dict[str, Handler]:
    """注册表。**页面能做的写操作必须都在这里** —— 没注册的就是不允许。"""
    table = [
        Handler(
            name="mute.add", label="停服一个会话",
            run=_mute_add, dry_run=_mute_add_preview,
            requires=("chat_id",), danger=True,
            notes="消息被直接丢弃；可带 until（ISO 时间）到期自动恢复",
        ),
        Handler(
            name="mute.remove", label="恢复一个会话",
            run=_mute_remove, dry_run=_mute_remove_preview,
            requires=("chat_id",), danger=True,
        ),
        Handler(
            name="user.persona", label="改用户人格",
            run=_user_update("persona"), dry_run=_user_update_preview("persona"),
            requires=("user",),
        ),
        Handler(
            name="user.prompt", label="改用户补充要求",
            run=_user_update("extra_prompt"), dry_run=_user_update_preview("extra_prompt"),
            requires=("user",),
        ),
        Handler(
            name="user.alias", label="改用户备注",
            run=_user_update("alias"), dry_run=_user_update_preview("alias"),
            requires=("user",),
        ),
        Handler(
            name="profile.set", label="改一条用户画像",
            run=_profile_set, dry_run=_profile_set_preview,
            requires=("section", "key"), danger=True,
            notes="scope=user/global/thread；人工写的会被锁定，自动总结不许覆盖",
        ),
        Handler(
            name="profile.remove", label="删一条用户画像",
            run=_profile_remove, dry_run=_profile_remove_preview,
            requires=("section", "key"), danger=True,
            notes="删掉这一层后，上层同名项会重新继承",
        ),
        Handler(
            name="agent.set", label="开关子智能体 / 改预算",
            run=_agent_set, dry_run=_agent_set_preview, requires=("name",),
            danger=True,
            notes="默认全部停用；启用后才能手动触发运行",
        ),
        Handler(
            name="proactive.set", label="改主动消息配置",
            run=_proactive_set, dry_run=_proactive_preview, requires=("key",),
            danger=False,
            notes="字段级：global 是默认，user 只覆盖它要改的项",
        ),
        Handler(
            name="proactive.reset", label="恢复继承主动配置",
            run=_proactive_reset, requires=("key",), danger=False,
        ),
        Handler(
            name="proactive.preview", label="预览一条主动消息",
            run=_proactive_preview_message, requires=("chat_id",), danger=False,
            notes="只生成给你看，不发送，也不改任何状态",
        ),
        Handler(
            name="proactive.cancel", label="取消主动排期",
            run=_proactive_cancel, requires=("chat_id",), danger=False,
        ),
        Handler(
            name="proactive.pause", label="暂停主动消息",
            run=_proactive_pause, requires=("chat_id",), danger=False,
        ),
        Handler(
            name="candidate.accept", label="接受提示词候选",
            run=_candidate_accept, dry_run=_candidate_accept_preview,
            requires=("candidate_id",), danger=True,
            notes="接受后才写规则；候选本身不改任何东西",
        ),
        Handler(
            name="candidate.reject", label="拒绝提示词候选",
            run=_candidate_reject, requires=("candidate_id",), danger=False,
            notes="拒绝会记录审批人，用于后续判断规则是否该调",
        ),
        Handler(
            name="agent.run", label="手动运行子智能体",
            run=_agent_run, requires=("name",), danger=True,
            notes="只产出报告/候选，不改记忆与提示词",
        ),
        Handler(
            name="rule.add", label="新建常驻规则",
            run=_rule_add, dry_run=_rule_add_preview,
            requires=("value",), danger=True,
            notes="scope=user/global/thread；key 留空会自动生成；下一轮生效",
        ),
        Handler(
            name="rule.disable", label="停用常驻规则",
            run=_rule_disable, requires=("key",), danger=True,
        ),
        Handler(
            name="rule.restore", label="恢复常驻规则",
            run=_rule_restore, requires=("key",), danger=True,
        ),
        Handler(
            name="tool.set", label="按用户开关工具",
            run=_tool_set, dry_run=_tool_set_preview,
            requires=("tool",), danger=True,
            notes="scope=user/global/thread；下一轮生效，无需重启",
        ),
        Handler(
            name="tool.remove", label="清掉工具覆盖（回到继承）",
            run=_tool_remove, requires=("tool",), danger=True,
        ),
        Handler(
            name="mcp.upsert", label="登记/修改 MCP 服务器",
            run=_mcp_upsert, requires=("name",), danger=True,
            notes="默认停用；真正拉起进程是下一步（本轮只做登记）",
        ),
        Handler(
            name="mcp.remove", label="删除 MCP 服务器",
            run=_mcp_remove, requires=("name",), danger=True,
        ),
        Handler(
            name="trace.cleanup", label="清理逐轮追踪",
            run=_trace_cleanup, long=True,
            notes="先删大块、汇总多留 3 倍时间；不动 L0 原话",
        ),
        Handler(
            name="llm.key.add", label="新增 LLM Key",
            run=_llm_key_add, dry_run=_llm_key_add_preview,
            requires=("label", "key"),
            notes="API 只返回掩码；当前没有激活 Key 时自动激活",
        ),
        Handler(
            name="llm.key.switch", label="切换 LLM Key",
            run=_llm_key_switch, dry_run=_llm_key_switch_preview,
            requires=("key_id",),
            notes="切换后新创建的客户端立刻生效；建议随后 reload 服务",
        ),
        Handler(
            name="llm.key.remove", label="删除 LLM Key",
            run=_llm_key_remove, dry_run=_llm_key_remove_preview,
            requires=("key_id",), danger=True,
            notes="删除后不可恢复；删激活 Key 时自动激活最近剩余 Key",
        ),
        Handler(
            name="service.stop", label="停止服务",
            run=_service_command("stop"), long=True, lock_scope="service",
            danger=True,
        ),
        Handler(
            name="service.start", label="后台启动服务",
            run=_service_command("start"), long=True, lock_scope="service",
        ),
        Handler(
            name="service.reload", label="重载服务（换新代码）",
            run=_service_command("reload"), long=True, lock_scope="service",
            danger=True,
        ),
    ]
    return {item.name: item for item in table}


# ---------------------------------------------------------------- 执行器

class OpsRunner:
    """提交 → 抢锁 → 执行 → 记账。一个进程里够用，也能被 CLI 直接调。"""

    def __init__(self, store: OpsStore | None = None,
                 log: Callable[[str], None] | None = None) -> None:
        self.store = store or OpsStore(ops_db_path())
        self.log = log or (lambda message: print(message))
        self.table = handlers()

    # ------------------------------------------------------------ 对外
    def submit(
        self,
        op_type: str,
        payload: dict[str, Any] | None = None,
        *,
        target: str = "",
        reason: str = "",
        requested_by: str = "user",
        idempotency_key: str | None = None,
        dry_run: bool = False,
        confirm_of: str | None = None,
        preview_hash: str | None = None,
    ) -> dict[str, Any]:
        # ★ 确认路径（2026-10-28）：把"预检"和"执行"绑在一起。
        #   不这样做的话，危险操作会出现"看的是 A、执行的是 B"：
        #   预检时的参数/目标状态到这中间可能变了。
        if confirm_of:
            return self.confirm(str(confirm_of), preview_hash=str(preview_hash or ""))

        handler = self.table.get(str(op_type))
        if handler is None:
            raise ValueError(
                f"没有这个操作：{op_type}"
                f"（可用：{', '.join(sorted(self.table))}）"
            )
        payload = dict(payload or {})
        _check_payload(handler, payload)

        op = self.store.create(
            op_type, target=target, requested_by=requested_by, reason=reason,
            payload=payload, idempotency_key=idempotency_key, dry_run=dry_run,
        )
        # 幂等命中：已经终态的直接返回（绝不重复执行）
        if self.store.is_terminal(op["status"]) or op["status"] == STATUS_RUNNING:
            self.log(f"[ops] 幂等命中，返回已有操作 {op['operation_id']}")
            return op

        # 危险操作没确认时：只给预览，不动真格
        if dry_run:
            return self._preview(handler, op, payload)

        if handler.lock_scope == "offline" and _service_running():
            self.store.mark(op["operation_id"], status=STATUS_FAILED, stage="scope",
                            error="这个操作要求服务已停止（offline），现在服务还在跑")
            return self.store.get(op["operation_id"]) or op

        return self._execute(handler, op, payload)

    def handlers_view(self) -> list[dict[str, Any]]:
        """页面要能列出"允许做哪些写操作"（含危险标记与参数要求）。"""
        return [
            {
                "type": item.name, "label": item.label,
                "requires": list(item.requires), "danger": item.danger,
                "long": item.long, "lock_scope": item.lock_scope,
                "notes": item.notes,
            }
            for item in sorted(self.table.values(), key=lambda h: h.name)
        ]

    def reconcile(self) -> dict[str, int]:
        """启动时对账：上次崩了留下的 running → interrupted（不自动重放）。"""
        fixed = 0
        for row in self.store.unfinished():
            if row["status"] == STATUS_RUNNING:
                self.store.mark(
                    row["operation_id"], status=STATUS_INTERRUPTED,
                    stage="reconcile",
                    error="进程在操作执行中退出（不自动重放：可能不是幂等操作）",
                )
                fixed += 1
        return {"interrupted": fixed}

    # ------------------------------------------------------------ 确认
    def confirm(self, operation_id: str, *, preview_hash: str = "") -> dict[str, Any]:
        """确认并执行**同一条**预检操作（而不是新建一条）。

        三道校验（缺一不可）：
        1. 这条操作必须是 `waiting_confirmation`（不能确认一个已执行/已失败的）；
        2. `preview_hash` 必须对得上（页面看到的参数 = 现在要执行的参数）；
        3. 距预检没过期，且**重跑一次预检结果没变**（目标状态没被人改过）。
        """
        op = self.store.get(str(operation_id))
        if op is None:
            raise ValueError(f"没有这条预检：{operation_id}")
        if str(op["status"]) != STATUS_WAITING:
            raise ValueError(
                f"这条操作不是待确认状态（当前 {op['status']}）：只能确认 dry-run 出来的操作"
            )
        handler = self.table.get(str(op["op_type"]))
        if handler is None:
            raise ValueError(f"没有这个操作：{op['op_type']}")
        expected = str(op.get("preview_hash") or "")
        if not expected or str(preview_hash or "") != expected:
            raise ValueError("preview_hash 对不上：预检的内容和现在要执行的不一致")
        expires = op.get("expires_at")
        if expires:
            try:
                deadline = datetime.fromisoformat(str(expires))
                if datetime.now(timezone.utc) > deadline:
                    raise ValueError("预检已过期，请重新 dry-run")
            except ValueError as exc:
                if "过期" in str(exc):
                    raise
        payload = json.loads(op.get("payload_json") or "{}")
        try:
            fresh = handler.dry_run(payload) if handler.dry_run else {"effect": "（无预览）"}
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"重新预检失败：{type(exc).__name__}: {exc}") from exc
        if _result_fingerprint(fresh) != str(op.get("preview_result_hash") or ""):
            raise ValueError(
                "预检之后目标状态变了（同一份参数现在的效果不同），请重新 dry-run 确认"
            )
        self.store.mark_confirmed(str(operation_id))
        return self._execute(handler, op, payload, allow_waiting=True)

    # ------------------------------------------------------------ 内部
    def _preview(self, handler: Handler, op: dict[str, Any],
                 payload: dict[str, Any]) -> dict[str, Any]:
        try:
            preview = handler.dry_run(payload) if handler.dry_run else {"effect": "（无预览）"}
        except Exception as exc:  # noqa: BLE001
            self.store.mark(op["operation_id"], status=STATUS_FAILED, stage="preview",
                            error=f"{type(exc).__name__}: {exc}")
            return self.store.get(op["operation_id"]) or op
        ttl = float(getattr(config, "OPS_PREVIEW_TTL_S", 300))
        expires_at = (
            datetime.now(timezone.utc).astimezone() + timedelta(seconds=ttl)
        ).isoformat(timespec="seconds")
        self.store.mark(op["operation_id"], stage="preview",
                        result={"preview": preview})
        self.store.set_preview(
            op["operation_id"],
            preview_hash=_fingerprint(op["op_type"], payload, op.get("target") or ""),
            result_hash=_result_fingerprint(preview),
            expires_at=expires_at,
        )
        return self.store.get(op["operation_id"]) or op

    def _execute(self, handler: Handler, op: dict[str, Any],
                 payload: dict[str, Any], *, allow_waiting: bool = False) -> dict[str, Any]:
        operation_id = str(op["operation_id"])
        if not self.store.claim(operation_id, allow_waiting=allow_waiting):
            self.store.mark(operation_id, status=STATUS_FAILED, stage="claim",
                            error="没抢到执行权（另一个执行器正在处理）")
            return self.store.get(operation_id) or op
        started = time.time()
        try:
            with _serialized(wait=LOCK_WAIT_S):
                result = handler.run(payload)
        except _Busy as exc:
            self.store.mark(operation_id, status=STATUS_FAILED, stage="lock",
                            error=str(exc), touch_finish=True)
            return self.store.get(operation_id) or op
        except TimeoutError as exc:
            self.store.mark(operation_id, status=STATUS_TIMEOUT, stage="run",
                            error=str(exc), touch_finish=True)
            return self.store.get(operation_id) or op
        except Exception as exc:  # noqa: BLE001
            self.store.mark(operation_id, status=STATUS_FAILED, stage="run",
                            error=f"{type(exc).__name__}: {exc}", touch_finish=True)
            return self.store.get(operation_id) or op
        # `after` 可能是 dict（改一条）也可能是 list（改一批），不能假设形状。
        raw_after = result.get("after") if isinstance(result, dict) else None
        if isinstance(raw_after, dict):
            after = {**raw_after, "elapsed_s": round(time.time() - started, 2)}
        else:
            after = {"elapsed_s": round(time.time() - started, 2),
                     "detail": raw_after}
        self.store.mark(
            operation_id, status=STATUS_OK, stage="done", result=result,
            before=(result.get("before") if isinstance(result, dict) else None),
            after=after, touch_finish=True,
        )
        return self.store.get(operation_id) or op


# ---------------------------------------------------------------- 锁与探测

class _Busy(RuntimeError):
    """没等到锁（执行器忙于别的写操作）。"""


class _serialized:
    """跨进程串行锁（文件锁）。进程内多次调用也天然串行（同一把文件）。"""

    def __init__(self, wait: float = LOCK_WAIT_S) -> None:
        self.wait = max(0.0, float(wait))
        self.path = lock_path()

    def __enter__(self):
        deadline = time.monotonic() + self.wait
        while True:
            try:
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, f"{os.getpid()} {time.time()}".encode("ascii"))
                os.close(fd)
                return self
            except FileExistsError:
                self._clear_if_stale()
                if time.monotonic() >= deadline:
                    raise _Busy(
                        f"执行器繁忙（{self.wait:.0f} 秒内没拿到写锁）："
                        "可能有一个写操作正在跑，稍后再试"
                    ) from None
                time.sleep(0.1)

    def _clear_if_stale(self) -> None:
        try:
            age = time.time() - self.path.stat().st_mtime
            if age > LOCK_TTL_S:
                self.path.unlink(missing_ok=True)
        except OSError:
            pass

    def __exit__(self, *exc_info) -> None:
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass
        return None


def _service_running() -> bool:
    """服务是不是活着（看 status.json 心跳 + PID）。读不出来就当没跑。"""
    try:
        sys.path.insert(0, str(ROOT / "tools"))
        import service_ctl

        status = service_ctl._read_status()
        if not status:
            return False
        return bool(service_ctl._alive(status) or service_ctl._pid_alive(status.get("pid")))
    except Exception:  # noqa: BLE001
        return False
