import { RefreshCw, Search } from "lucide-react";
import { DataState } from "../../../components/DataState";
import { Badge, Button, Panel } from "../../../components/ui";
import { useRules } from "../hooks/useRules";

export function RulesPage() {
  const rules = useRules();
  return <div className="page-stack">
    <header className="page-heading"><div><h1>常驻规则</h1><p>只读查看每轮注入的指令。修改入口在后续版本开放。</p></div><Button onClick={rules.refresh}><RefreshCw size={15} />刷新</Button></header>
    <Panel className="filter-panel"><label className="search-field"><Search size={16} /><input value={rules.query} onChange={(event) => rules.setQuery(event.target.value)} placeholder="搜索规则、值、scope 或 owner" /></label></Panel>
    <Panel title="规则列表" subtitle={`${rules.items.length} 条 · 按 key 排序`}>
      <DataState loading={rules.loading} error={rules.error} empty={rules.items.length === 0} emptyTitle="没有匹配的规则" onRetry={rules.refresh}>
        <div className="rule-list">{rules.items.map((item) => <article className="rule-row" key={`${item.scope}-${item.owner_id}-${item.key}`}><div><Badge tone={item.scope === "global" ? "purple" : "neutral"}>{item.scope || "默认"}</Badge><strong>{item.key}</strong><span>优先级 {item.priority}</span></div><p>{item.value}</p><footer>{item.owner_id || "全局"} · {item.status || "active"}</footer></article>)}</div>
      </DataState>
    </Panel>
  </div>;
}
