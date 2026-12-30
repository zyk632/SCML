import { KeyRound, Plus, RefreshCw, Trash2 } from "lucide-react";
import { useState } from "react";
import { DataState } from "../../../components/DataState";
import { Badge, Button, Panel } from "../../../components/ui";
import { formatDateTime } from "../../../format";
import { useOperations } from "../../ops/hooks/OperationContext";
import { useKeys } from "../hooks/useKeys";

export function KeysPage() {
  const keys = useKeys();
  const { execute, busyType } = useOperations();
  const [label, setLabel] = useState("");
  const [provider, setProvider] = useState("deepseek");
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [note, setNote] = useState("");
  const [activate, setActivate] = useState(true);

  function addKey() {
    if (!label.trim() || !apiKey.trim()) return;
    void execute({
      type: "llm.key.add",
      payload: {
        label: label.trim(), key: apiKey.trim(), provider: provider.trim() || "deepseek",
        base_url: baseUrl.trim(), note: note.trim(), activate,
      },
      target: label.trim(),
      reason: "管理页新增 LLM Key",
    }, { confirmationName: label.trim(), successMessage: "Key 已新增" })
      .then(() => { setLabel(""); setApiKey(""); setNote(""); setBaseUrl(""); setActivate(true); })
      .catch(() => undefined);
  }

  function switchKey(key: { key_id: string; label: string }) {
    void execute({ type: "llm.key.switch", payload: { key_id: key.key_id }, target: key.label, reason: "管理页切换 LLM Key" }, { confirmationName: key.label, successMessage: `已切换到 ${key.label}` }).catch(() => undefined);
  }

  function removeKey(key: { key_id: string; label: string }) {
    void execute({ type: "llm.key.remove", payload: { key_id: key.key_id }, target: key.label, reason: "管理页删除 LLM Key" }, { confirmationName: key.label, successMessage: `已删除 ${key.label}` }).catch(() => undefined);
  }

  return (
    <div className="page-stack">
      <header className="page-heading"><div><h1>LLM API Key</h1><p>多 Key 登记、一键切换；明文只在本地存储，页面只显示掩码。</p></div><Button onClick={keys.refresh}><RefreshCw size={15} />刷新</Button></header>
      <DataState loading={keys.loading && !keys.current} error={keys.error} empty={!keys.current} emptyTitle="还没有读取到 Key 信息" onRetry={keys.refresh}>
        {keys.current ? <Panel className="key-current-panel" title="当前生效 Key" subtitle="新创建的 LLM 客户端会立即使用它">
          <div className="key-current"><span className="status-dot success" /><div><strong>{keys.current.label}</strong><code>{keys.current.masked}</code><p>来源：{keys.current.source === "key_store" ? "页面登记表" : keys.current.source === "env" ? ".env 配置" : "未配置"}</p></div></div>
        </Panel> : null}
      </DataState>
      <Panel title="已登记 Key" subtitle={`${keys.items.length} 个 · 按激活状态排序`}>
        <DataState loading={keys.loading && !keys.items.length} error={keys.error} empty={keys.items.length === 0} emptyTitle="还没有登记 Key" emptyDescription="新增第一个 Key 时会自动设为激活。" onRetry={keys.refresh}>
          <div className="rule-list">
            {keys.items.map((item) => <article className="key-row" key={item.key_id}>
              <div className="key-row-main">
                <div><Badge tone={item.active ? "success" : "neutral"} dot>{item.active ? "激活" : "备用"}</Badge><strong>{item.label}</strong><span>{item.provider}</span></div>
                <code>{item.masked}</code>
                {item.base_url ? <small>{item.base_url}</small> : null}
                {item.note ? <p>{item.note}</p> : null}
                <footer>创建于 {formatDateTime(item.created_at)} · 更新于 {formatDateTime(item.updated_at)}</footer>
              </div>
              <div className="key-row-actions">
                <Button size="sm" variant={item.active ? "ghost" : "secondary"} disabled={item.active} loading={busyType === "llm.key.switch"} onClick={() => switchKey(item)}>切换为激活</Button>
                <Button size="sm" variant="ghost" loading={busyType === "llm.key.remove"} onClick={() => removeKey(item)}><Trash2 size={14} />删除</Button>
              </div>
            </article>)}
          </div>
        </DataState>
      </Panel>
      <Panel title={<span><Plus size={16} />新增 Key</span>} subtitle="明文写入本地数据库，页面永远只返回掩码">
        <div className="edit-grid key-editor">
          <label className="field-label">名称<input className="text-input" value={label} onChange={(event) => setLabel(event.target.value)} placeholder="主用 / 备用 / 测试号" /></label>
          <label className="field-label">提供方<select className="text-input" value={provider} onChange={(event) => setProvider(event.target.value)}><option value="deepseek">deepseek</option><option value="ollama">ollama</option><option value="other">other</option></select></label>
          <label className="field-label">Base URL（可留空用默认）<input className="text-input" value={baseUrl} onChange={(event) => setBaseUrl(event.target.value)} placeholder="https://api.deepseek.com" /></label>
          <label className="field-label field-wide">API Key<textarea className="text-input textarea" value={apiKey} onChange={(event) => setApiKey(event.target.value)} placeholder="sk-..." /></label>
          <label className="field-label">备注<input className="text-input" value={note} onChange={(event) => setNote(event.target.value)} placeholder="有效期 / 用途" /></label>
          <label className="check-field"><input type="checkbox" checked={activate} onChange={(event) => setActivate(event.target.checked)} />当前没有激活 Key 时自动激活</label>
          <div className="field-wide button-row"><Button variant="primary" loading={busyType === "llm.key.add"} disabled={!label.trim() || !apiKey.trim()} onClick={addKey}><KeyRound size={15} />保存</Button></div>
        </div>
      </Panel>
    </div>
  );
}
