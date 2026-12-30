import { ChevronRight, MessageSquareText } from "lucide-react";
import type { TraceSummary } from "../../../api/contracts";
import { formatDateTime, formatDuration, formatNumber, shortId } from "../../../format";
import { labelOf, ROUTE_SIGNAL, TRACE_STATUS } from "../../../labels";
import { Badge, type Tone } from "../../../components/ui";

function statusTone(status: string): Tone {
  if (["ok", "succeeded"].includes(status)) return "success";
  if (["failed", "error"].includes(status)) return "danger";
  if (["running", "partial"].includes(status)) return "warning";
  return "neutral";
}

export function TraceTable({ items, onSelect, compact = false }: {
  items: TraceSummary[];
  onSelect: (traceId: string) => void;
  compact?: boolean;
}) {
  return (
    <div className={`trace-list ${compact ? "trace-list-compact" : ""}`}>
      {items.map((item) => (
        <button className="trace-row" key={item.trace_id} onClick={() => onSelect(item.trace_id)}>
          <div className="trace-main">
            <div className="trace-title-line">
              <Badge tone={statusTone(item.status)} dot>{labelOf(TRACE_STATUS, item.status, item.status || "未知")}</Badge>
              <span className="trace-time">{formatDateTime(item.started_at)}</span>
              <code className="trace-id">{shortId(item.trace_id, 8, 4)}</code>
            </div>
            <div className="trace-input">{item.input_text || <span className="muted">未记录输入原文</span>}</div>
            {!compact && item.reply_text ? <div className="trace-reply">{item.reply_text}</div> : null}
            <div className="trace-meta">
              <span><MessageSquareText size={13} />{item.bubble_count} 气泡</span>
              <span>{formatDuration(item.latency_ms)}</span>
              <span>{formatNumber(item.prompt_tokens + item.completion_tokens)} tokens</span>
              {item.route_signal ? <span className="route-label">{labelOf(ROUTE_SIGNAL, item.route_signal)}</span> : null}
            </div>
          </div>
          <ChevronRight className="row-chevron" size={18} />
        </button>
      ))}
    </div>
  );
}
