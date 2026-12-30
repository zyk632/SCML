import { RefreshCw, Search } from "lucide-react";
import { useState } from "react";
import type { Operation } from "../../../api/contracts";
import { Drawer } from "../../../components/Overlay";
import { DataState } from "../../../components/DataState";
import { JsonView } from "../../../components/JsonView";
import { Badge, Button, CopyButton, KeyValue, Panel, type Tone } from "../../../components/ui";
import { formatDateTime, shortId } from "../../../format";
import { labelOf, OP_STATUS } from "../../../labels";
import { useOperationList } from "../hooks/useOperationList";
import { useOperations } from "../hooks/OperationContext";

function opTone(status: string): Tone {
  if (status === "succeeded") return "success";
  if (["failed", "timed_out", "interrupted"].includes(status)) return "danger";
  if (status === "waiting_confirmation") return "warning";
  return "info";
}

function OperationDrawer({ operation, onClose }: { operation: Operation; onClose: () => void }) {
  return <Drawer title="操作详情" subtitle={<code>{operation.operation_id}</code>} onClose={onClose} wide>
    <div className="operation-detail">
      <div className="detail-actions"><Badge tone={opTone(operation.status)} dot>{labelOf(OP_STATUS, operation.status)}</Badge><CopyButton text={JSON.stringify(operation, null, 2)} label="复制台账" /></div>
      <dl className="key-value-grid">
        <KeyValue label="类型" value={operation.op_type} mono />
        <KeyValue label="目标" value={operation.target || "—"} />
        <KeyValue label="操作者" value={operation.requested_by || "管理页面"} />
        <KeyValue label="原因" value={operation.reason || "—"} />
        <KeyValue label="创建时间" value={formatDateTime(operation.created_at, true)} />
        <KeyValue label="完成时间" value={formatDateTime(operation.finished_at, true)} />
      </dl>
      {operation.error ? <div className="form-error">{operation.error}</div> : null}
      <section className="detail-section"><h3>参数</h3><JsonView value={operation.payload} /></section>
      <section className="detail-section"><h3>修改前</h3><JsonView value={operation.before} /></section>
      <section className="detail-section"><h3>修改后 / 结果</h3><JsonView value={operation.after ?? operation.result} /></section>
    </div>
  </Drawer>;
}

export function OpsPage() {
  const operations = useOperationList();
  const { handlers } = useOperations();
  const [selected, setSelected] = useState<Operation | null>(null);
  return <div className="page-stack">
    <header className="page-heading"><div><h1>操作台账</h1><p>每一次写操作都可回到操作号、参数、修改前后和最终结果。</p></div><Button onClick={operations.refresh}><RefreshCw size={15} />刷新</Button></header>
    <Panel className="filter-panel"><div className="filters"><label className="search-field"><Search size={16} /><input value={operations.query} onChange={(event) => operations.setQuery(event.target.value)} placeholder="搜索操作、目标、原因或操作号" /></label><select className="text-input select-compact" value={operations.status} onChange={(event) => operations.setStatus(event.target.value)}><option value="">全部状态</option>{Object.entries(OP_STATUS).map(([value, label]) => <option value={value} key={value}>{label}</option>)}</select></div></Panel>
    <Panel title="最近操作" subtitle={`${operations.items.length} 条 · 能力清单 ${handlers.length} 项`}>
      <DataState loading={operations.loading} error={operations.error} empty={operations.items.length === 0} emptyTitle="还没有写操作" onRetry={operations.refresh}>
        <div className="ops-table">{operations.items.map((item) => <button className="ops-row" key={item.operation_id} onClick={() => setSelected(item)}>
          <div><Badge tone={opTone(item.status)} dot>{labelOf(OP_STATUS, item.status)}</Badge><strong>{handlers.find((handler) => handler.type === item.op_type)?.label || item.op_type}</strong><p>{item.target || "—"}</p></div>
          <span>{item.reason || "未填写原因"}</span><code>{shortId(item.operation_id, 8, 4)}</code><time>{formatDateTime(item.created_at)}</time>
        </button>)}</div>
      </DataState>
    </Panel>
    {selected ? <OperationDrawer operation={selected} onClose={() => setSelected(null)} /> : null}
  </div>;
}
