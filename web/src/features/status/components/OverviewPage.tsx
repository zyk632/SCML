import { Activity, ArrowRight, Coins, MessageSquareText, Play, RefreshCw, RotateCcw, Square, TimerReset } from "lucide-react";
import { useState } from "react";
import { DataState } from "../../../components/DataState";
import { Badge, Button, KeyValue, Panel } from "../../../components/ui";
import { formatDateTime, formatNumber, totalTokens } from "../../../format";
import { useOperations } from "../../ops/hooks/OperationContext";
import { useTraceList } from "../../traces/hooks/useTraceList";
import { TraceDrawer } from "../../traces/components/TraceDrawer";
import { TraceTable } from "../../traces/components/TraceTable";
import { useStatus } from "../hooks/useStatus";

function numericStat(stats: Record<string, unknown> | null | undefined, keys: string[]): number {
  for (const key of keys) {
    const value = stats?.[key];
    if (typeof value === "number") return value;
  }
  return 0;
}

export function OverviewPage({ onOpenTraces }: { onOpenTraces: () => void }) {
  const { status, health, loading, error, refresh } = useStatus();
  const { execute, busyType } = useOperations();
  const traces = useTraceList(6);
  const [selected, setSelected] = useState<string | null>(null);
  const alive = Boolean(status?.alive);
  const stats = status?.stats;

  function control(type: string) {
    void execute({ type, target: "机器人服务", reason: "管理页服务控制" }, {
      confirmationName: "机器人服务",
      successMessage: type === "service.stop" ? "服务已停止" : "服务操作已完成",
    }).catch(() => undefined);
  }

  return (
    <div className="page-stack">
      <header className="page-heading"><div><span className="eyebrow">CONTROL ROOM</span><h1>系统总览</h1><p>先看服务是否健康，再钻进任何一轮回答的现场。</p></div><Button onClick={() => { refresh(); traces.refresh(); }}><RefreshCw size={15} />刷新状态</Button></header>
      <DataState loading={loading && !status} error={error} empty={!status} emptyTitle="拿不到服务状态" onRetry={refresh}>
        {status ? <>
          <section className="status-grid">
            <article className="metric-card service-metric">
              <div className="metric-top"><span className={`metric-icon ${alive ? "success-bg" : "danger-bg"}`}><Activity size={19} /></span><Badge tone={alive ? "success" : "danger"} dot>{alive ? "运行中" : "已停止"}</Badge></div>
              <div className="metric-value">{alive ? "服务正常" : "服务未运行"}</div>
              <p>{status.persona || "未指定人格"} · PID {status.pid || "—"}</p>
            </article>
            <article className="metric-card"><div className="metric-top"><span className="metric-icon purple-bg"><MessageSquareText size={19} /></span><span className="metric-label">今日消息</span></div><div className="metric-value">{formatNumber(numericStat(stats, ["today_messages", "message_count", "messages"]))}</div><p>按服务状态文件统计</p></article>
            <article className="metric-card"><div className="metric-top"><span className="metric-icon warning-bg"><Coins size={19} /></span><span className="metric-label">今日 Token</span></div><div className="metric-value">{formatNumber(totalTokens(stats))}</div><p>输入与输出合计</p></article>
            <article className="metric-card"><div className="metric-top"><span className="metric-icon info-bg"><TimerReset size={19} /></span><span className="metric-label">运行版本</span></div><div className="metric-value version-value">{health?.version || "未记录"}</div><p>启动于 {formatDateTime(status.started_at)}</p></article>
          </section>
          <Panel title="服务控制" subtitle="写操作统一经过预检、幂等和审计；页面不会直接触碰进程。">
            <div className="service-control-row">
              <dl className="key-value-grid service-facts"><KeyValue label="状态" value={status.state || (alive ? "running" : "stopped")} /><KeyValue label="最近心跳" value={formatDateTime(status.updated_at, true)} /><KeyValue label="工作目录" value={status.directory || "—"} mono /></dl>
              <div className="service-buttons">
                {/* 按钮必须反映真实状态：运行中时"启动"是灰的，"停止"才是可点的红色。
                    以前两个都是亮色，按完根本不知道现在到底在跑还是停了。 */}
                <Button
                  variant={alive ? "secondary" : "primary"}
                  disabled={alive}
                  loading={busyType === "service.start"}
                  onClick={() => control("service.start")}
                >
                  <Play size={15} />{alive ? "已在运行" : "启动"}
                </Button>
                <Button loading={busyType === "service.reload"} onClick={() => control("service.reload")}><RotateCcw size={15} />重载</Button>
                <Button
                  variant="danger"
                  disabled={!alive}
                  loading={busyType === "service.stop"}
                  onClick={() => control("service.stop")}
                >
                  <Square size={14} />{alive ? "停止" : "已停止"}
                </Button>
              </div>
            </div>
          </Panel>
        </> : null}
      </DataState>
      <Panel title="最近对话" subtitle="点击任意一轮，查看当时实际发生了什么" actions={<Button variant="ghost" onClick={onOpenTraces}>全部对话<ArrowRight size={15} /></Button>}>
        <DataState loading={traces.loading} error={traces.error} empty={traces.items.length === 0} emptyTitle="还没有对话记录" onRetry={traces.refresh}>
          <TraceTable items={traces.items} onSelect={setSelected} compact />
        </DataState>
      </Panel>
      {selected ? <TraceDrawer traceId={selected} onClose={() => setSelected(null)} /> : null}
    </div>
  );
}
