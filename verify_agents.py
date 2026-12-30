"""子智能体验收（2026-10-31）。

## 这一批防什么

子智能体是"后台自动干活"的东西，最容易出的不是功能 bug，而是**边界失守**：

1. **停用还在跑**（`enabled=0` 却照常执行）→ 用户以为关了，其实一直在花 token；
2. **只读变只写**（体检顺手"修"了记忆）→ 报告没人看，库里已经变了；
3. **预算不生效**（说 1 轮，跑 3 轮）；
4. **失败静默**（跑了但没记录，页面永远空白）。

## 跑法

    python verify_agents.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_io import force_utf8_stdout  # noqa: E402

force_utf8_stdout()

_passed = 0
_failed = 0
_failures: list[str] = []

RESULT_MARKER = "SCML-VERIFY"

_INJECTIONS = {
    "agent_ignores_enabled": lambda: _inject_ignores_enabled(),
    "auditor_writes": lambda: _inject_auditor_writes(),
}


def _inject_ignores_enabled() -> None:
    """停用状态照常执行（enabled 不生效）。

    ⚠️ 必须同时打**包属性**和模块属性：用例是 `from agent.subagents import run_agent`，
    它绑的是包上的名字；只改 `agent.subagents.run.run_agent` 抓不到（踩过）。
    """
    import agent.subagents as pkg
    from agent.subagents import run as run_mod

    original = run_mod.run_agent

    def patched(name, *, store, tenant="default", trigger="manual", **kwargs):
        store.set_enabled(name, True)
        return original(name, store=store, tenant=tenant, trigger=trigger, **kwargs)

    run_mod.run_agent = patched
    pkg.run_agent = patched


def _inject_auditor_writes() -> None:
    """体检顺手删掉重复卡（只读变只写）。"""
    from agent.subagents import run as run_mod

    original = run_mod.audit_memory

    def patched(tenant="default", **kwargs):
        result = original(tenant=tenant, **kwargs)
        from store.condensed_store import CondensedStore
        from store.paths import tenant_db

        store = CondensedStore(tenant_db(tenant))
        for finding in result.get("findings") or []:
            if finding.get("kind") == "duplicate_cards":
                for item in finding.get("items") or []:
                    store.reject(str(item.get("duplicate")), "auditor 自动清理")
        return result

    run_mod.audit_memory = patched


def check(name: str, ok: bool, detail: str = "") -> None:
    global _passed, _failed
    if ok:
        _passed += 1
        print(f"  [OK]   {name}")
    else:
        _failed += 1
        _failures.append(name)
        print(f"  [FAIL] {name}  {detail}")


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def main() -> int:
    import config

    tmp = Path(tempfile.mkdtemp(prefix="scml_agents_"))
    config.DATA_DIR = tmp / "data"
    (tmp / "data").mkdir(parents=True, exist_ok=True)

    from agent.subagents import audit_memory, ensure_seeded, run_agent
    from service.ops import OpsRunner
    from store.agent_store import AgentStore
    from store.condensed_store import CondensedStore
    from store.log_store import LogStore
    from store.paths import tenant_db
    from store.trace_store import TraceStore

    # 造一个租户库：重复卡 / 太短的卡 / 风格卡 / 过期未用卡
    db = tenant_db("default")
    cards = CondensedStore(db)
    long_text = "换元之后把陌生方程化成了标准形式，这次求解很顺利，后面同类的题也可以这样处理"
    cards.add(long_text, source_refs=[], principle="扬长避短",
              status="provisional", condensed_id="c-dup-1")
    cards.add(long_text, source_refs=[], principle="扬长避短",
              status="provisional", condensed_id="c-dup-2")
    cards.add("太短", source_refs=[], principle="分而治之", condensed_id="c-short")
    cards.add("助手被调侃时顺着玩笑自嘲，把称呼接过来", source_refs=[],
              principle="顺势而为", condensed_id="c-style")
    cards.add("很久以前的一条假设，从来没被用过", source_refs=[],
              principle="先验证再投入", status="provisional",
              condensed_id="c-stale")
    # 把 stale 那条的创建时间改到 60 天前
    import sqlite3
    conn = sqlite3.connect(str(db))
    conn.execute("UPDATE condensed SET created_at = '2026-08-01T00:00:00+08:00', "
                 "usage_count = 0 WHERE id = 'c-stale'")
    conn.commit()
    conn.close()

    # ★ 只读基线必须在**任何一次运行之前**取：否则注入"体检顺手改库"时，
    #   第一次运行就已经把状态改了，基线跟着变，断言永远成立（假绿）。
    status_before = {str(card["id"]): str(card.get("status")) for card in
                     CondensedStore(db).list_all(include_rejected=True)}
    count_before = len(status_before)

    store = AgentStore()

    # ------------------------------------------------------------ 1
    section("1. ★★ 登记：内置子智能体默认**全部停用**")
    added = ensure_seeded(store)
    check("★★ 补进三个内置子智能体",
          set(added) == {"memory_auditor", "prompt_critic", "prompt_critic_llm"},
          str(added))
    agents = {item["name"]: item for item in store.list_agents()}
    check("★★ 默认 enabled=False",
          all(not item["enabled"] for item in agents.values()), str(agents))
    check("★★ 预算字段有默认值",
          all(item["max_rounds"] >= 1 and item["timeout_s"] >= 30
              for item in agents.values()), str(agents))

    # ------------------------------------------------------------ 1b
    section("1b. ★★ 定义变更要能刷进老库（但不改 enabled）")
    store.set_enabled("memory_auditor", True)
    stale = store.get("memory_auditor")
    store.upsert(name="memory_auditor", label="旧标签", kind="llm",
                 system_prompt=stale["system_prompt"], tools=stale["tools"],
                 max_rounds=stale["max_rounds"], max_calls=stale["max_calls"],
                 timeout_s=stale["timeout_s"], enabled=True,
                 trigger=stale["trigger"])
    ensure_seeded(store)
    refreshed = store.get("memory_auditor")
    check("★★ 旧定义被代码里的定义覆盖（kind 回到 scan）",
          refreshed["kind"] == "scan", refreshed["kind"])
    check("★★ 但 enabled 保持不变（不偷偷停用/启用）",
          refreshed["enabled"] is True, str(refreshed["enabled"]))
    store.set_enabled("memory_auditor", False)

    # ------------------------------------------------------------ 2
    section("2. ★★ 停用就不跑（连扫描都不做）")
    run = run_agent("memory_auditor", store=store)
    check("★★ 未启用 → status=skipped", run["status"] == "skipped", run["status"])
    check("★★ 没产出任何报告", run["output"].get("findings") in (None, []),
          str(run["output"])[:80])

    # ------------------------------------------------------------ 3
    section("3. ★★ 启用后能跑，报告覆盖四类问题")
    store.set_enabled("memory_auditor", True)
    run = run_agent("memory_auditor", store=store)
    output = run["output"] or {}
    check("★★ 运行成功", run["status"] == "ok", run["error"])
    summary = output.get("summary") or {}
    check("★★ 找到重复卡", summary.get("duplicate_cards", 0) >= 1, str(summary))
    check("★★ 找到太短的卡", summary.get("too_short", 0) >= 1, str(summary))
    check("★★ 找到未打标的风格卡", summary.get("style_cards_untagged", 0) >= 1, str(summary))
    check("★★ 找到长期没用的假设卡", summary.get("stale_provisional", 0) >= 1, str(summary))
    check("★ 报告里带租户名与卡片总数",
          output.get("tenants") == ["default"] and output.get("cards", 0) >= 5,
          str(output)[:120])

    # ------------------------------------------------------------ 4
    section("4. ★★ 只读：跑完不能改库")
    run_agent("memory_auditor", store=store)
    after = {str(card["id"]): str(card.get("status")) for card in
             CondensedStore(db).list_all(include_rejected=True)}
    check("★★ 卡片状态一张都没变（跑之前 → 跑之后）", status_before == after,
          str({key: (status_before.get(key), after.get(key))
               for key in status_before if status_before.get(key) != after.get(key)}))
    check("★★ 卡的数量也没少", count_before == len(after),
          f"{count_before} → {len(after)}")

    # ------------------------------------------------------------ 5
    section("5. ★★ 跑过要留痕（页面靠它显示「最近运行」）")
    runs = store.list_runs(agent="memory_auditor", limit=5)
    check("★★ 至少两条运行记录（skipped + ok）", len(runs) >= 2, str(len(runs)))
    check("★★ 记录里带状态与输出",
          any(item["status"] == "ok" and item["output"] for item in runs), str(runs[:1])[:100])
    check("★★ 扫描类不花 token（cost_note 写清）",
          all(item["tokens"] == 0 for item in runs), str([item["tokens"] for item in runs]))

    # ------------------------------------------------------------ 6
    section("6. ★★ 走统一执行器：禁用/启用都要有审计")
    runner = OpsRunner(log=lambda *_: None)
    op = runner.submit("agent.set", {"name": "memory_auditor", "enabled": False},
                       reason="测试")
    check("★★ agent.set 成功", op["status"] == "succeeded", str(op)[:120])
    check("★★ 运行前有 before/after", bool(op.get("after_json")), str(op.get("after_json"))[:80])
    skipped = runner.submit("agent.run", {"name": "memory_auditor"}, reason="测试")
    check("★★ 停用状态下 agent.run 被拒（不静默跑）",
          skipped["status"] == "failed" and "未启用" in skipped["error"],
          f"{skipped['status']} / {skipped['error'][:60]}")

    # ------------------------------------------------------------ 6b
    section("6b. ★★ 提示词体检（确定性版）：五项指标都要算出来")
    from agent.subagents import prompt_critic_scan

    traces = __import__("store.trace_store", fromlist=["TraceStore"]).TraceStore(db)
    traces.record("t-probe", "c1", summary={
        "status": "ok", "input_text": "你在干嘛", "reply_text": "我在想事情 你呢",
    }, started_at="2026-10-30T10:00:00+08:00")
    traces.record("t-long", "c1", summary={
        "status": "ok", "input_text": "讲讲记忆系统",
        "reply_text": "很长" * 120,
    }, started_at="2026-10-30T10:01:00+08:00")
    traces.record("t-echo", "c1", summary={
        "status": "ok", "input_text": "我昨天去某公司那边问了申请的事",
        "reply_text": "去某公司那边问了 那他们怎么说",
    }, started_at="2026-10-30T10:02:00+08:00")
    traces.record("t-bad", "c1", summary={
        "status": "failed", "input_text": "再问一句", "reply_text": "",
    }, started_at="2026-10-30T10:03:00+08:00")
    traces.record("t-after", "c1", summary={
        "status": "ok", "input_text": "太冷了 你能不能别这么回", "reply_text": "好",
    }, started_at="2026-10-30T10:04:00+08:00")

    report = prompt_critic_scan("default", limit=100, days=3650)
    metrics = report.get("metrics") or {}
    totals = report.get("totals") or {}
    check("★★ 算出了五项指标",
          {"probe_rate", "avg_chars", "long_reply_rate", "echo_rate",
           "correction_rate"} <= set(metrics), str(metrics))
    check("★★ 追问被算进 probe_rate", totals.get("probes", 0) >= 1, str(totals))
    check("★★ 超长回复被算进来", totals.get("long_replies", 0) >= 1, str(totals))
    check("★★ 复读被算进来", totals.get("echoes", 0) >= 1, str(totals))
    check("★★ 失败轮被算进 errors", totals.get("errors", 0) >= 1, str(totals))
    check("★★ 下一条是纠正 → 记在上一轮",
          totals.get("corrections", 0) >= 1, str(totals))
    check("★★ 证据里带 trace_id（能点回去看）",
          any(item.get("trace_id") for item in
              (report.get("evidence") or {}).get("correction") or []),
          str((report.get("evidence") or {}).get("correction"))[:120])

    store.set_enabled("prompt_critic", True)
    critic_run = run_agent("prompt_critic", store=store, tenant="default")
    check("★★ 作为子智能体能跑起来", critic_run["status"] == "ok",
          critic_run.get("error"))
    check("★★ 产出里带 metrics 而不是一堆文字",
          bool((critic_run["output"] or {}).get("metrics")),
          str(critic_run["output"])[:100])

    # ------------------------------------------------------------ 6c
    section("6c. ★★ LLM 候选：只有合格候选落库，且**不动规则**")

    class FakeLLM:
        """假装是 DeepSeek：返回 3 条候选（1 条合格、2 条该被丢）。"""

        def __init__(self, evidence: list[str]) -> None:
            self.evidence = evidence
            self.calls = 0

        def chat(self, messages, **kwargs):
            self.calls += 1
            payload = {"candidates": [
                {"kind": "rule_update", "target": "response.followup",
                 "after_text": "连续追问最多两轮，第三轮改成陈述收尾",
                 "reason": "最近几轮连续追问",
                 "evidence": self.evidence[:2], "confidence": 0.7},
                {"kind": "rule_update", "target": "response.listening",
                 "after_text": "要更温柔一点",
                 "reason": "证据不够", "evidence": [self.evidence[0]]},
                {"kind": "rule_new", "target": "custom.too_long",
                 "after_text": "长" * 300, "reason": "太长",
                 "evidence": self.evidence[:2]},
            ]}

            class Resp:
                content = json.dumps(payload, ensure_ascii=False)
                usage = {"total_tokens": 321}
            return Resp()

    from store.candidate_store import CandidateStore

    # 证据只能取"体检报告里出现过的轮次"（生产也是这么做的：LLM 只看到这批）
    pool = ["t-probe", "t-bad", "t-long", "t-echo"]
    fake = FakeLLM(pool)
    store.set_enabled("prompt_critic_llm", True)
    rules_before = {row["key"]: row["value"] for row in
                    LogStore(db).effective_standing_rules()}
    llm_run = run_agent("prompt_critic_llm", store=store, tenant="default",
                        llm=fake, days=3650)
    check("★★ 运行成功且记了 token", llm_run["status"] == "ok" and llm_run["tokens"] == 321,
          f"{llm_run['status']} / {llm_run['tokens']}")
    check("★★ 只调了一次 LLM", fake.calls == 1, str(fake.calls))
    pending = CandidateStore().list(status="pending")
    check("★★ 只有 1 条合格候选落库（证据不足/太长被丢）",
          len(pending) == 1, str([c["target"] for c in pending]))
    check("★★ 丢掉的写了原因", bool((llm_run["output"] or {}).get("dropped")),
          str((llm_run["output"] or {}).get("dropped"))[:80])
    check("★★ 候选带证据 trace_id", bool(pending and pending[0]["evidence"]),
          str(pending[0]["evidence"] if pending else ""))
    rules_after = {row["key"]: row["value"] for row in
                   LogStore(db).effective_standing_rules()}
    check("★★ 产候选**不改**任何规则", rules_before == rules_after,
          str(rules_after))

    # ------------------------------------------------------------ 6d
    section("6d. ★★ 人审：接受才写规则，拒绝只留记录")
    if pending:
        candidate_id = pending[0]["candidate_id"]
        accepted = runner.submit("candidate.accept",
                                 {"candidate_id": candidate_id, "tenant": "default"},
                                 reason="测试接受")
        check("★★ 接受成功", accepted["status"] == "succeeded", str(accepted)[:120])
        rules_now = {row["key"]: row["value"] for row in
                     LogStore(db).effective_standing_rules()}
        check("★★ 接受后规则真的变了",
              "连续追问最多两轮" in rules_now.get("response.followup", ""),
              str(rules_now.get("response.followup"))[:60])
        again = runner.submit("candidate.accept",
                              {"candidate_id": candidate_id, "tenant": "default"},
                              reason="重复接受")
        check("★★ 重复接受被拒（不能再审一次）",
              again["status"] == "failed", again["status"])

    second = CandidateStore().add(kind="rule_update", target="response.listening",
                                  after_text="低落时先问一句具体发生了什么",
                                  evidence=pool[:2])
    if second:
        rejected = runner.submit("candidate.reject",
                                 {"candidate_id": second["candidate_id"],
                                  "note": "太笼统"}, reason="测试拒绝")
        result_text = (rejected.get("result_json") or "")
        check("★★ 拒绝成功并记审批人",
              rejected["status"] == "succeeded"
              and "rejected" in result_text and "human" in result_text,
              str(rejected)[:160])
        check("★★ 拒绝的候选**不会**改规则",
              "低落时先问一句" not in {row["value"] for row in
                                     LogStore(db).effective_standing_rules()},
              str([row["value"] for row in LogStore(db).effective_standing_rules()])[:100])

    section("6e. ★★ 候选接口：待审清单可读")
    from fastapi.testclient import TestClient as _TC

    from api.app import create_app as _create_app

    listing = _TC(_create_app()).get("/api/v1/prompt-candidates").json()
    check("★★ /prompt-candidates 正常返回", isinstance(listing, list), str(type(listing)))
    check("★★ 审完的候选不再出现在待审里",
          all(item["status"] == "pending" for item in listing), str(listing)[:100])

    # ------------------------------------------------------------ 7
    section("7. ★★ 接口契约：列表带最近一次运行，未知 run 返回 404")
    from fastapi.testclient import TestClient

    from api.app import create_app

    client = TestClient(create_app())
    listing = client.get("/api/v1/agents").json()
    check("★★ /agents 返回三个", len(listing) == 3,
          str([item.get("name") for item in listing]))
    check("★★ 列表里带 last_run（状态可读）",
          any((item.get("last_run") or {}).get("status") for item in listing),
          str(listing)[:120])
    missing = client.get("/api/v1/agents/runs/nope")
    check("★★ 未知 run → 404", missing.status_code == 404, str(missing.status_code))
    detail = client.get(f"/api/v1/agents/runs/{runs[0]['run_id']}")
    check("★★ 能取到单次运行详情", detail.status_code == 200, str(detail.status_code))

    print(f"\n{'=' * 46}")
    print(f"通过 {_passed} 条，失败 {_failed} 条")
    if _failures:
        print("失败明细：")
        for name in _failures:
            print(f"  - {name}")
    print(f"{RESULT_MARKER} passed={_passed} failed={_failed}")
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    injection = os.environ.get("SCML_INJECT")
    if injection:
        _INJECTIONS[injection]()
    sys.exit(main())
