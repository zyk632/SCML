import { AlertCircle, Database, FileText, GitBranch, LoaderCircle } from "lucide-react";
import type { TraceBlobName } from "../../../api/contracts";
import { Drawer } from "../../../components/Overlay";
import { DataState } from "../../../components/DataState";
import { JsonView, PromptView } from "../../../components/JsonView";
import { Badge, Button, CopyButton, KeyValue } from "../../../components/ui";
import { blobSizeText, formatDateTime, formatDuration, formatTokens, shortId } from "../../../format";
import { BLOB_LABELS, labelOf, ROUTE_SIGNAL } from "../../../labels";
import { useTraceDetail } from "../hooks/useTraceDetail";

const BLOB_NAMES: TraceBlobName[] = ["prompt", "retrieval", "working_set", "config", "trim", "bubbles"];

function RetrievalView({ value }: { value: unknown }) {
  if (!Array.isArray(value)) return <JsonView value={value} />;
  if (value.length === 0) return <JsonView value={value} emptyText="本轮没有检索命中" />;
  return (
    <div className="retrieval-list">
      {value.map((raw, index) => {
        const item = (raw || {}) as Record<string, unknown>;
        const scores = Object.entries(item).filter(([key, score]) => key.includes("score") && typeof score === "number");
        const content = item.content || item.principle || item.title || item.text || item.value;
        return <article className="retrieval-card" key={index}>
          <header><strong>命中 #{index + 1}</strong><div>{scores.map(([key, score]) => <code key={key}>{key}={Number(score).toFixed(3)}</code>)}</div></header>
          <p>{typeof content === "string" ? content : <JsonView value={raw} />}</p>
          <footer>{[item.source_layer, item.layer, item.source, item.thread_id].filter(Boolean).map(String).join(" · ") || "来源未记录"}</footer>
        </article>;
      })}
    </div>
  );
}

export function TraceDrawer({ traceId, onClose }: { traceId: string; onClose: () => void }) {
  const { detail, loading, error, blobs, blobLoading, blobErrors, loadBlob } = useTraceDetail(traceId);
  const blobMeta = detail?.blob_meta || {};
  const diagnostic = JSON.stringify({ summary: detail, loaded_blobs: blobs }, null, 2);
  return (
    <Drawer title="单轮诊断" subtitle={<code>{traceId}</code>} onClose={onClose} wide>
      <DataState loading={loading} error={error} empty={!detail} emptyTitle="没有找到这轮记录" onRetry={() => window.location.reload()}>
        {detail ? <div className="trace-detail">
          <div className="detail-actions"><Badge tone={detail.error ? "danger" : "success"} dot>{detail.status}</Badge><CopyButton text={diagnostic} label="复制当前诊断" /></div>
          <section className="conversation-pair">
            <div className="message user-message"><span>输入</span><p>{detail.input_text || "未记录输入原文"}</p></div>
            <div className="message bot-message"><span>回复</span><p>{detail.reply_text || detail.error || "未记录回复"}</p></div>
          </section>
          <section className="detail-section">
            <h3><GitBranch size={16} />决策与用量</h3>
            <dl className="key-value-grid">
              <KeyValue label="开始时间" value={formatDateTime(detail.started_at, true)} />
              <KeyValue label="耗时" value={formatDuration(detail.latency_ms)} />
              <KeyValue label="Token（输入 / 输出）" value={formatTokens(detail.prompt_tokens, detail.completion_tokens)} />
              <KeyValue label="LLM 调用 / 气泡" value={`${detail.llm_calls} / ${detail.bubble_count}`} />
              <KeyValue label="归线信号" value={labelOf(ROUTE_SIGNAL, detail.route_signal)} />
              <KeyValue label="人格" value={detail.persona || "默认"} />
              <KeyValue label="话题线" value={detail.thread_id ? shortId(detail.thread_id, 12, 6) : "—"} mono />
              <KeyValue label="代码版本" value={detail.git_version || "—"} mono />
            </dl>
            {detail.route_why ? <div className="reason-box"><strong>归线原因</strong><p>{detail.route_why}</p></div> : null}
            {detail.memory_route_reason ? <div className="reason-box"><strong>记忆路由</strong><p>{detail.memory_route} · {detail.memory_route_reason}</p></div> : null}
          </section>
          <section className="detail-section">
            <h3><Database size={16} />运行快照 <small>展开时才加载正文</small></h3>
            <div className="blob-list">
              {BLOB_NAMES.map((name) => {
                const value = blobs[name];
                const blobError = blobErrors[name];
                const hasMeta = Object.keys(blobMeta).some((key) => key.startsWith(name));
                return <details className="blob-section" key={name} onToggle={(event) => {
                  if (event.currentTarget.open) void loadBlob(name);
                }}>
                  <summary><span className="blob-title"><FileText size={15} />{BLOB_LABELS[name]}</span><span className="blob-meta">{blobLoading === name ? <LoaderCircle size={14} className="spin" /> : null}{hasMeta ? blobSizeText(blobMeta, name) : "未采集"}</span></summary>
                  <div className="blob-content">
                    {blobLoading === name ? <div className="inline-empty"><LoaderCircle size={17} className="spin" />正在读取这一块</div> : null}
                    {blobError ? <div className="form-error"><AlertCircle size={14} />{blobError instanceof Error ? blobError.message : "加载失败"}</div> : null}
                    {value !== undefined ? (name === "prompt" ? <PromptView value={value} /> : name === "retrieval" ? <RetrievalView value={value} /> : <JsonView value={value} />) : null}
                    {!hasMeta && value === undefined && blobLoading !== name && !blobError ? <Button size="sm" onClick={() => void loadBlob(name)}>检查是否有历史数据</Button> : null}
                  </div>
                </details>;
              })}
            </div>
          </section>
        </div> : null}
      </DataState>
    </Drawer>
  );
}
