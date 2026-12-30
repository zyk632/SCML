import { RefreshCw, Search, SlidersHorizontal } from "lucide-react";
import { useEffect, useState } from "react";
import { listTenants, type TenantsInfo } from "../api";
import { DataState } from "../../../components/DataState";
import { Button, Panel } from "../../../components/ui";
import { useTraceList } from "../hooks/useTraceList";
import { TraceDrawer } from "./TraceDrawer";
import { TraceTable } from "./TraceTable";

export function TracesPage() {
  const traceList = useTraceList(50);
  const [selected, setSelected] = useState<string | null>(null);
  const [tenants, setTenants] = useState<TenantsInfo[]>([]);

  // 有哪些会话库（每个 chat 一个）。老后端没有这个接口 → 隐藏选择器，不影响使用。
  useEffect(() => {
    let active = true;
    listTenants().then((items) => { if (active) setTenants(items); }).catch(() => undefined);
    return () => { active = false; };
  }, []);
  return (
    <div className="page-stack">
      <header className="page-heading"><div><h1>对话诊断</h1><p>每一轮的输入、决策、检索和真实 Prompt，都回到同一份运行快照。</p></div><Button onClick={traceList.refresh}><RefreshCw size={15} />刷新</Button></header>
      <Panel className="filter-panel">
        <div className="filters">
          <label className="search-field"><Search size={16} /><input value={traceList.query} onChange={(event) => traceList.setQuery(event.target.value)} placeholder="搜索输入、回复、trace 或话题线" /></label>
          <label className="select-field"><SlidersHorizontal size={15} /><select value={traceList.status} onChange={(event) => traceList.setStatus(event.target.value)}><option value="">全部状态</option><option value="ok">完成</option><option value="failed">失败</option><option value="running">处理中</option></select></label>
          <input className="text-input chat-filter" value={traceList.chatId} onChange={(event) => traceList.setChatId(event.target.value)} placeholder="按 chat_id 筛选" />
          {tenants.length > 1 ? (
            <label className="select-field"><SlidersHorizontal size={15} /><select value={traceList.tenant} onChange={(event) => traceList.setTenant(event.target.value)}>
              <option value="all">全部会话库（{tenants.length}）</option>
              {tenants.map((item) => <option key={item.name} value={item.name}>{item.name}（{item.trace_count ?? 0}）</option>)}
            </select></label>
          ) : null}
        </div>
      </Panel>
      <Panel title="最近对话" subtitle={`${traceList.items.length} 条记录 · 列表不包含大型快照`}>
        <DataState loading={traceList.loading} error={traceList.error} empty={traceList.items.length === 0} emptyTitle="没有符合条件的对话" emptyDescription="可以调整筛选，或等机器人完成下一轮回复。" onRetry={traceList.refresh}>
          <TraceTable items={traceList.items} onSelect={setSelected} />
          {traceList.nextCursor ? <div className="load-more"><Button loading={traceList.loadingMore} onClick={() => void traceList.loadMore()}>加载更多</Button></div> : null}
        </DataState>
      </Panel>
      {selected ? <TraceDrawer traceId={selected} onClose={() => setSelected(null)} /> : null}
    </div>
  );
}
