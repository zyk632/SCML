import { FileText, Pause, Play, RefreshCw, Search, Terminal } from "lucide-react";
import { useState } from "react";
import type { LogLine, LogSource } from "../../../api/contracts";
import { DataState } from "../../../components/DataState";
import { Modal } from "../../../components/Overlay";
import { Badge, Button, Panel } from "../../../components/ui";
import { getLogContext } from "../api";
import { useLogs } from "../hooks/useLogs";

function levelTone(level: string): "danger" | "warning" | "neutral" {
  if (level === "error") return "danger";
  if (level === "warn") return "warning";
  return "neutral";
}

function SourceTab({ item, active, onClick }: { item: LogSource; active: boolean; onClick: () => void }) {
  return (
    <button className={`log-source ${active ? "active" : ""}`} onClick={onClick} title={item.note}>
      <span className="log-source-title">{item.label}</span>
      <span className="log-source-meta">
        {item.available ? `${Math.max(1, Math.round(item.size / 1024))} KB` : "暂无日志"}
      </span>
    </button>
  );
}

export function LogsPage() {
  const logs = useLogs();
  const [detail, setDetail] = useState<{ source: string; lineNo: number } | null>(null);
  const [context, setContext] = useState<LogLine[] | null>(null);
  const [contextError, setContextError] = useState("");
  const [contextLoading, setContextLoading] = useState(false);

  async function openLine(row: LogLine) {
    setDetail({ source: logs.data?.source || logs.source, lineNo: row.line_no });
    setContext(null);
    setContextError("");
    setContextLoading(true);
    try {
      const result = await getLogContext(logs.source, row.line_no);
      setContext(result.items ?? []);
    } catch (reason) {
      setContextError(reason instanceof Error ? reason.message : "读不到上下文");
    } finally {
      setContextLoading(false);
    }
  }

  const sources = logs.data?.sources ?? [];

  return (
    <div className="page-stack">
      <header className="page-heading">
        <div>
          <h1>日志</h1>
          <p>分三个来源：机器人本体、启动控制台、管理 API。点任意一行看它前后发生了什么。</p>
        </div>
        <div className="button-row">
          <Button size="sm" onClick={() => logs.setAuto(!logs.auto)}>
            {logs.auto ? <Pause size={14} /> : <Play size={14} />}
            {logs.auto ? "暂停自动刷新" : "继续自动刷新"}
          </Button>
          <Button size="sm" onClick={logs.refresh}><RefreshCw size={14} />刷新</Button>
        </div>
      </header>

      <Panel
        title={<span><Terminal size={16} />日志来源</span>}
        subtitle={logs.data?.file ? logs.data.file : "还没读到日志文件"}
      >
        <div className="log-sources">
          {sources.map((item) => (
            <SourceTab
              key={item.source}
              item={item}
              active={item.source === logs.source}
              onClick={() => logs.setSource(item.source as typeof logs.source)}
            />
          ))}
          {!sources.length ? <span className="muted-text">正在读取来源…</span> : null}
        </div>
      </Panel>

      <Panel
        title={<span><FileText size={16} />最近日志</span>}
        subtitle={logs.auto ? "每 5 秒自动刷新" : "已暂停自动刷新"}
        actions={
          <div className="log-toolbar">
            <div className="search-field">
              <Search size={15} />
              <input
                value={logs.query}
                onChange={(event) => logs.setQuery(event.target.value)}
                placeholder="过滤关键词（如 thread / [!] / 错误码）"
              />
            </div>
            <select
              className="text-input log-tail-select"
              value={logs.tail}
              onChange={(event) => logs.setTail(Number(event.target.value))}
            >
              <option value={100}>最近 100 行</option>
              <option value={200}>最近 200 行</option>
              <option value={500}>最近 500 行</option>
              <option value={1000}>最近 1000 行</option>
            </select>
          </div>
        }
      >
        <DataState
          loading={logs.loading && !logs.data}
          error={logs.error}
          empty={!(logs.data?.items ?? []).length}
          emptyTitle={logs.data?.available ? "这个来源还没有内容" : "还没有这个来源的日志"}
          emptyDescription="先启动机器人本体，或者用页面做几次操作，日志就会出来。"
          onRetry={logs.refresh}
        >
          <div className="log-list">
            {(logs.data?.items ?? []).map((row) => (
              <button className={`log-row level-${row.level}`} key={row.line_no} onClick={() => void openLine(row)}>
                <span className="log-line-no">{row.line_no}</span>
                <span className="log-time">{row.time || "—"}</span>
                <Badge tone={levelTone(row.level)}>{row.level}</Badge>
                <span className="log-text">{row.text}</span>
              </button>
            ))}
          </div>
        </DataState>
      </Panel>

      {detail ? (
        <Modal
          title={`第 ${detail.lineNo} 行前后`}
          description={`来源：${detail.source}　·　点左右两侧的空白或按 Esc 关闭`}
          width="900px"
          onClose={() => setDetail(null)}
        >
          {contextLoading ? <p className="muted-text">正在读取上下文…</p> : null}
          {contextError ? <p className="form-error">{contextError}</p> : null}
          {context ? (
            <div className="log-context">
              {context.map((row) => (
                <div className={`log-context-line ${row.focus ? "focus" : ""}`} key={row.line_no}>
                  <span className="log-line-no">{row.line_no}</span>
                  <span className="log-text">{row.text}</span>
                </div>
              ))}
            </div>
          ) : null}
        </Modal>
      ) : null}
    </div>
  );
}
