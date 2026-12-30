"""子智能体的登记表与运行记录（2026-10-31）。

## 是什么

**子智能体 = 有名字、有提示词、有预算的后台任务执行者。**
它不参与聊天主链路，只在需要时跑一次，产出结构化结果。

## 两种类型（`kind`）

- `scan`：**确定性扫描**，不调 LLM。例如 `memory_auditor` 找重复卡/过期卡/格式问题。
  好处是零成本、结果可复现、写测试容易。
- `llm`：有界循环（LLM + 工具），例如后面的 `prompt_critic`。
  一样的预算上限、一样的只读边界。

## 三条硬边界（写在表结构里）

1. `enabled` **默认 0** —— 新登记的子智能体不会自己跑；
2. 运行记录里存 `tokens` / `cost_note`，**超预算的状态是 `budget_exceeded`**，不是"继续跑"；
3. 产出只写 `agent_run.output_json`；要改记忆/提示词，必须生成"候选"并等人审（下一步）。
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent (
    name        TEXT PRIMARY KEY,
    label       TEXT NOT NULL DEFAULT '',
    kind        TEXT NOT NULL DEFAULT 'scan'
                CHECK (kind IN ('scan','llm')),
    system_prompt TEXT NOT NULL DEFAULT '',
    tools_json  TEXT NOT NULL DEFAULT '[]',
    max_rounds  INTEGER NOT NULL DEFAULT 3,
    max_calls   INTEGER NOT NULL DEFAULT 5,
    timeout_s   INTEGER NOT NULL DEFAULT 120,
    enabled     INTEGER NOT NULL DEFAULT 0,
    trigger     TEXT NOT NULL DEFAULT 'manual',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_run (
    run_id      TEXT PRIMARY KEY,
    agent       TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'queued',
    trigger     TEXT NOT NULL DEFAULT 'manual',
    tenant      TEXT NOT NULL DEFAULT '',
    input_json  TEXT NOT NULL DEFAULT '{}',
    output_json TEXT NOT NULL DEFAULT '{}',
    tokens      INTEGER NOT NULL DEFAULT 0,
    cost_note   TEXT NOT NULL DEFAULT '',
    error       TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    started_at  TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_agent_run_agent ON agent_run(agent, created_at DESC);
"""

_STATUSES = ("queued", "running", "ok", "failed", "budget_exceeded", "skipped", "disabled")


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _db_path() -> Path:
    from store.paths import admin_db

    return admin_db()


class AgentStore:
    """子智能体定义 + 运行记录。SQL 只在这里。"""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path else _db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._cursor() as conn:
            conn.executescript(_SCHEMA)

    @contextlib.contextmanager
    def _cursor(self):
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------ 定义
    def upsert(self, *, name: str, label: str = "", kind: str = "scan",
               system_prompt: str = "", tools: list[str] | None = None,
               max_rounds: int = 3, max_calls: int = 5, timeout_s: int = 120,
               enabled: bool = False, trigger: str = "manual") -> dict[str, Any]:
        clean = str(name or "").strip()
        if not clean:
            raise ValueError("name 不能为空")
        if kind not in {"scan", "llm"}:
            raise ValueError("kind 只能是 scan / llm")
        moment = _now()
        with self._cursor() as conn:
            conn.execute(
                """INSERT INTO agent
                   (name, label, kind, system_prompt, tools_json, max_rounds,
                    max_calls, timeout_s, enabled, trigger, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(name) DO UPDATE SET
                     label = excluded.label, kind = excluded.kind,
                     system_prompt = excluded.system_prompt,
                     tools_json = excluded.tools_json,
                     max_rounds = excluded.max_rounds,
                     max_calls = excluded.max_calls,
                     timeout_s = excluded.timeout_s,
                     enabled = excluded.enabled,
                     trigger = excluded.trigger,
                     updated_at = excluded.updated_at""",
                (clean, str(label or clean), kind, str(system_prompt or ""),
                 json.dumps(list(tools or []), ensure_ascii=False),
                 int(max_rounds), int(max_calls), int(timeout_s),
                 1 if enabled else 0, str(trigger or "manual"), moment, moment),
            )
        return self.get(clean) or {}

    def set_enabled(self, name: str, enabled: bool) -> dict[str, Any]:
        with self._cursor() as conn:
            conn.execute(
                "UPDATE agent SET enabled = ?, updated_at = ? WHERE name = ?",
                (1 if enabled else 0, _now(), str(name)),
            )
        return self.get(name) or {}

    def get(self, name: str) -> dict[str, Any] | None:
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT * FROM agent WHERE name = ?", (str(name),)
            ).fetchone()
        return self._view(row) if row else None

    def list_agents(self) -> list[dict[str, Any]]:
        with self._cursor() as conn:
            rows = conn.execute(
                "SELECT * FROM agent ORDER BY enabled DESC, name"
            ).fetchall()
        return [self._view(row) for row in rows]

    @staticmethod
    def _view(row: sqlite3.Row) -> dict[str, Any]:
        try:
            tools = json.loads(row["tools_json"] or "[]")
        except json.JSONDecodeError:
            tools = []
        return {
            "name": str(row["name"]), "label": str(row["label"] or row["name"]),
            "kind": str(row["kind"]),
            "system_prompt": str(row["system_prompt"] or ""),
            "tools": tools if isinstance(tools, list) else [],
            "max_rounds": int(row["max_rounds"]),
            "max_calls": int(row["max_calls"]),
            "timeout_s": int(row["timeout_s"]),
            "enabled": bool(row["enabled"]),
            "trigger": str(row["trigger"]),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

    # ------------------------------------------------------------ 运行记录
    def start_run(self, agent: str, *, trigger: str = "manual",
                  tenant: str = "", input_payload: dict | None = None) -> dict[str, Any]:
        run_id = uuid.uuid4().hex[:16]
        with self._cursor() as conn:
            conn.execute(
                """INSERT INTO agent_run
                   (run_id, agent, status, trigger, tenant, input_json,
                    created_at, started_at)
                   VALUES (?, ?, 'running', ?, ?, ?, ?, ?)""",
                (run_id, str(agent), str(trigger), str(tenant),
                 json.dumps(input_payload or {}, ensure_ascii=False),
                 _now(), _now()),
            )
        return self.get_run(run_id) or {}

    def finish_run(self, run_id: str, *, status: str,
                   output: Any = None, tokens: int = 0,
                   cost_note: str = "", error: str = "") -> dict[str, Any]:
        if status not in _STATUSES:
            raise ValueError(f"未知状态：{status}")
        with self._cursor() as conn:
            conn.execute(
                """UPDATE agent_run
                   SET status = ?, output_json = ?, tokens = ?, cost_note = ?,
                       error = ?, finished_at = ?
                   WHERE run_id = ?""",
                (status, json.dumps(output or {}, ensure_ascii=False),
                 int(tokens), str(cost_note or ""), str(error or ""),
                 _now(), str(run_id)),
            )
        return self.get_run(run_id) or {}

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._cursor() as conn:
            row = conn.execute(
                "SELECT * FROM agent_run WHERE run_id = ?", (str(run_id),)
            ).fetchone()
        return self._view_run(row) if row else None

    def list_runs(self, *, agent: str | None = None,
                  limit: int = 30) -> list[dict[str, Any]]:
        sql = "SELECT * FROM agent_run"
        params: list[Any] = []
        if agent:
            sql += " WHERE agent = ?"
            params.append(str(agent))
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with self._cursor() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
        return [self._view_run(row) for row in rows]

    @staticmethod
    def _view_run(row: sqlite3.Row) -> dict[str, Any]:
        def parse(text: Any) -> Any:
            try:
                return json.loads(str(text or "{}"))
            except json.JSONDecodeError:
                return {}

        return {
            "run_id": str(row["run_id"]), "agent": str(row["agent"]),
            "status": str(row["status"]), "trigger": str(row["trigger"]),
            "tenant": str(row["tenant"]),
            "input": parse(row["input_json"]), "output": parse(row["output_json"]),
            "tokens": int(row["tokens"]), "cost_note": str(row["cost_note"] or ""),
            "error": str(row["error"] or ""),
            "created_at": str(row["created_at"]),
            "started_at": row["started_at"], "finished_at": row["finished_at"],
        }
