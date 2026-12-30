import { RefreshCw, Search, ShieldAlert, UsersRound } from "lucide-react";
import { useState } from "react";
import type { UserRow } from "../../../api/contracts";
import { DataState } from "../../../components/DataState";
import { Badge, Button, Panel } from "../../../components/ui";
import { chatKind, formatDateTime, userNumber } from "../../../format";
import { useUsers } from "../hooks/useUsers";
import { UserDrawer } from "./UserDrawer";

export function UsersPage() {
  const users = useUsers();
  const [selected, setSelected] = useState<UserRow | null>(null);
  const mutedCount = users.items.filter((item) => users.mutedMap.has(item.chat_id)).length;
  const customCount = users.items.filter((item) => item.persona || item.extra_prompt).length;
  return (
    <div className="page-stack">
      <header className="page-heading"><div><h1>用户与会话</h1><p>按会话管理人读序号、人格、补充要求、画像事实和停服状态。</p></div><Button onClick={users.refresh}><RefreshCw size={15} />刷新</Button></header>
      <section className="mini-metrics">
        <div><span><UsersRound size={16} />会话总数</span><strong>{users.items.length}</strong></div>
        <div><span><ShieldAlert size={16} />当前停服</span><strong>{mutedCount}</strong></div>
        <div><span><ShieldAlert size={16} />有独立设置</span><strong>{customCount}</strong></div>
      </section>
      <Panel className="filter-panel"><div className="filters"><label className="search-field"><Search size={16} /><input value={users.query} onChange={(event) => users.setQuery(event.target.value)} placeholder="搜索 U 编号、备注、chat_id 或人格" /></label><label className="check-field"><input type="checkbox" checked={users.showMutedOnly} onChange={(event) => users.setShowMutedOnly(event.target.checked)} />只看已停服</label></div></Panel>
      <Panel title="会话列表" subtitle="技术身份是 chat_id；U 编号只用于人读和沟通">
        <DataState loading={users.loading} error={users.error} empty={users.items.length === 0} emptyTitle="没有匹配的会话" onRetry={users.refresh}>
          <div className="user-list">{users.items.map((item) => {
            const muted = users.mutedMap.get(item.chat_id);
            return <button className="user-row" key={item.chat_id} onClick={() => setSelected(item)}>
              <div className="avatar">{userNumber(item.user_no).slice(-2)}</div>
              <div className="user-row-main"><div><strong>{userNumber(item.user_no)}</strong><span>{item.alias || "未命名"}</span></div><code>{item.chat_id}</code><p>人格 {item.persona || "全局默认"} · 更新于 {formatDateTime(item.updated_at)}</p></div>
              <div className="user-row-side"><Badge tone="info">{chatKind(item.chat_id)}</Badge>{muted ? <Badge tone="danger" dot>已停服</Badge> : <Badge tone="success" dot>服务中</Badge>}</div>
            </button>;
          })}</div>
        </DataState>
      </Panel>
      {selected ? <UserDrawer user={selected} muted={users.mutedMap.get(selected.chat_id)} onClose={() => setSelected(null)} /> : null}
    </div>
  );
}
