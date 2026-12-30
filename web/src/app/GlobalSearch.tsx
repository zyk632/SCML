import { MessageSquareText, Search, UserRound } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Modal } from "../components/Overlay";
import { SkeletonRows } from "../components/ui";
import { formatDateTime, userNumber } from "../format";
import { listTraces } from "../features/traces/api";
import { listUsers } from "../features/users/api";
import type { Page } from "./navigation";

type SearchItem = { kind: "trace" | "user"; id: string; title: string; subtitle: string };

export function GlobalSearch({ open, onClose, onNavigate }: { open: boolean; onClose: () => void; onNavigate: (page: Page) => void }) {
  const [query, setQuery] = useState("");
  const [loading, setLoading] = useState(false);
  const [items, setItems] = useState<SearchItem[]>([]);

  useEffect(() => {
    if (!open) return;
    let active = true;
    setLoading(true);
    Promise.all([listUsers(100), listTraces({ limit: 80 })]).then(([users, traces]) => {
      if (!active) return;
      setItems([
        ...users.items.map((item) => ({ kind: "user" as const, id: item.chat_id, title: `${userNumber(item.user_no)} · ${item.alias || "未命名会话"}`, subtitle: item.chat_id })),
        ...traces.items.map((item) => ({ kind: "trace" as const, id: item.trace_id, title: item.input_text || item.trace_id, subtitle: `${formatDateTime(item.started_at)} · ${item.trace_id}` })),
      ]);
    }).catch(() => { if (active) setItems([]); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [open]);

  const results = useMemo(() => {
    const text = query.trim().toLowerCase();
    if (!text) return items.slice(0, 12);
    return items.filter((item) => `${item.title}\n${item.subtitle}`.toLowerCase().includes(text)).slice(0, 20);
  }, [items, query]);

  if (!open) return null;
  return <Modal title="全局搜索" description="搜索会话、用户序号、最近对话和 trace ID" onClose={onClose} width="680px">
    <div className="command-panel">
      <label className="search-field command-input"><Search size={18} /><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="输入 U003、chat 尾号、原话或 trace ID" autoFocus /></label>
      {loading ? <SkeletonRows count={3} /> : <div className="command-results">{results.length === 0 ? <div className="data-state"><h3>没有匹配结果</h3><p>换个编号、关键词或完整 trace ID。</p></div> : results.map((item) => <button className="command-result" key={`${item.kind}-${item.id}`} onClick={() => { onNavigate(item.kind === "trace" ? "traces" : "users"); onClose(); }}>
        <span className={`command-icon ${item.kind}`}>{item.kind === "trace" ? <MessageSquareText size={17} /> : <UserRound size={17} />}</span><span><strong>{item.title}</strong><small>{item.subtitle}</small></span>
      </button>)}</div>}
    </div>
  </Modal>;
}
