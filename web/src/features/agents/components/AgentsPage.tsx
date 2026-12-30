import { Bot, Play, RefreshCw, ShieldCheck, Square } from "lucide-react";
import { useState } from "react";
import type { AgentRow, AgentRun } from "../../../api/contracts";
import { DataState } from "../../../components/DataState";
import { Modal } from "../../../components/Overlay";
import { Badge, Button, Panel } from "../../../components/ui";
import { formatDateTime } from "../../../format";
import { useOperations } from "../../ops/hooks/OperationContext";
import { useAgentRuns, useAgents } from "../hooks/useAgents";

function statusTone(status = ""): "success" | "danger" | "warning" | "neutral" {
  if (status === "ok") return "success";
  if (status === "failed") return "danger";
  if (status === "skipped" || status === "budget_exceeded") return "warning";
  return "neutral";
}

function runLine(run: AgentRun) {
  return (
    <div className="agent-run-row" key={run.run_id}>
      <span className="agent-run-time">{formatDateTime(run.created_at, true)}</span>
      <Badge tone={statusTone(run.status)} dot>{run.status}</Badge>
      <span>{run.tokens ? `${run.tokens} tokens` : "无 LLM 成本"}</span>
      <span>{run.error ? run.error.slice(0, 40) : run.cost_note || "—"}</span>
    </div>
  );
}

function AgentCard({ agent, onOpenRuns }: { agent: AgentRow; onOpenRuns: () => void }) {
  const { execute, busyType } = useOperations();
  const last = agent.last_run || null;

  function toggle() {
    void execute(
      {
        type: "agent.set",
        payload: { name: agent.name, enabled: !agent.enabled },
        target: agent.name,
        reason: agent.enabled ? "控制台停用子智能体" : "控制台启用子智能体",
      },
      { confirmationName: agent.label, successMessage: agent.enabled ? "已停用" : "已启用" },
    ).catch(() => undefined);
  }

  function run() {
    void execute(
      { type: "agent.run", payload: { name: agent.name }, target: agent.name, reason: "控制台手动运行" },
      { confirmationName: agent.label, successMessage: "运行完成" },
    ).catch(() => undefined);
  }

  return (
    <article className="agent-card">
      <header>
        <div>
          <strong>{agent.label}</strong>
          <code>{agent.name}</code>
        </div>
        <Badge tone={agent.enabled ? "success" : "neutral"} dot>
          {agent.enabled ? "已启用" : "停用中"}
        </Badge>
      </header>
      <dl className="prompt-metrics">
        <div><dt>类型</dt><dd>{agent.kind === "scan" ? "确定性扫描（不花 token）" : "LLM 循环"}</dd></div>
        <div><dt>预算</dt><dd>{agent.max_rounds} 轮 / {agent.max_calls} 次 / {agent.timeout_s}s</dd></div>
        <div><dt>最近一次</dt><dd>{last ? `${last.status} · ${formatDateTime(last.created_at, true)}` : "还没跑过"}</dd></div>
        <div><dt>成本</dt><dd>{last?.cost_note || "—"}</dd></div>
      </dl>
      <div className="button-row">
        <Button size="sm" variant={agent.enabled ? "secondary" : "primary"} loading={busyType === "agent.set"} onClick={toggle}>
          {agent.enabled ? <><Square size={14} />停用</> : <><ShieldCheck size={14} />启用</>}
        </Button>
        <Button size="sm" loading={busyType === "agent.run"} disabled={!agent.enabled} onClick={run}>
          <Play size={14} />运行一次
        </Button>
        <Button size="sm" variant="ghost" onClick={onOpenRuns}>运行记录</Button>
      </div>
      <p className="field-help">
        <ShieldCheck size={13} />
        子智能体**只读**：产出报告或候选，不会直接改记忆与提示词。
      </p>
    </article>
  );
}

export function AgentsPage() {
  const agents = useAgents();
  const [openName, setOpenName] = useState<string | null>(null);
  const runs = useAgentRuns(openName, Boolean(openName));

  return (
    <div className="page-stack">
      <header className="page-heading">
        <div>
          <h1>子智能体</h1>
          <p>后台任务执行者：默认全部停用，只产出报告/候选，不直接改记忆和提示词。</p>
        </div>
        <Button onClick={() => void agents.refresh()}><RefreshCw size={15} />刷新</Button>
      </header>

      <Panel
        title={<span><Bot size={16} />已登记（{agents.agents.length}）</span>}
        subtitle="停用时点运行不会执行；启停与运行都会记进操作台账"
      >
        <DataState
          loading={agents.loading && !agents.agents.length}
          error={agents.error}
          empty={!agents.agents.length}
          emptyTitle="还没有登记子智能体"
          emptyDescription="内置的会在第一次打开本页时自动补登记。"
          onRetry={agents.refresh}
        >
          <div className="prompt-cards">
            {agents.agents.map((agent) => (
              <AgentCard key={agent.name} agent={agent} onOpenRuns={() => setOpenName(agent.name)} />
            ))}
          </div>
        </DataState>
      </Panel>

      {openName ? (
        <Modal title={`运行记录 · ${openName}`} onClose={() => setOpenName(null)} width="860px">
          {runs.loading ? <p className="muted-text">正在读取…</p> : null}
          {!runs.loading && !runs.runs.length ? <p className="muted-text">还没有运行记录。</p> : null}
          <div className="agent-runs">{runs.runs.map(runLine)}</div>
          {runs.runs.length ? (
            <div className="button-row" style={{ marginTop: 12 }}>
              <Button size="sm" onClick={() => void runs.openRun(runs.runs[0].run_id)}>看最近一次的报告</Button>
            </div>
          ) : null}
        </Modal>
      ) : null}

      {runs.detail ? (
        <Modal
          title={`报告 · ${runs.detail.agent}`}
          description={`${runs.detail.status} · ${formatDateTime(runs.detail.created_at, true)}${runs.detail.tokens ? ` · ${runs.detail.tokens} tokens` : ""}`}
          onClose={runs.closeDetail}
          width="820px"
        >
          <div className="report-box">
            {Object.keys(runs.detail.output || {}).length
              ? <pre>{JSON.stringify(runs.detail.output, null, 2)}</pre>
              : <p className="muted-text">{runs.detail.error || "这次没有输出"}</p>}
          </div>
        </Modal>
      ) : null}
    </div>
  );
}
