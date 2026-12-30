import { Bot, ClipboardList, FileText, KeyRound, Zap, LayoutDashboard, MessagesSquare, ScrollText, Search, UsersRound } from "lucide-react";
import { useEffect, useState } from "react";
import { AuthProvider } from "./app/AuthContext";
import { GlobalSearch } from "./app/GlobalSearch";
import { hashForPage, pageFromHash, type Page } from "./app/navigation";
import { OperationProvider } from "./features/ops/hooks/OperationContext";
import { OpsPage } from "./features/ops/components/OpsPage";
import { RulesPage } from "./features/rules/components/RulesPage";
import { OverviewPage } from "./features/status/components/OverviewPage";
import { TracesPage } from "./features/traces/components/TracesPage";
import { UsersPage } from "./features/users/components/UsersPage";
import { KeysPage } from "./features/keys/components/KeysPage";
import { LogsPage } from "./features/logs/components/LogsPage";
import { AgentsPage } from "./features/agents/components/AgentsPage";
import { AutomationPage } from "./features/automation/components/AutomationPage";
import { PromptsPage } from "./features/prompts/components/PromptsPage";

const NAV_ITEMS: Array<{ page: Page; label: string; icon: typeof LayoutDashboard }> = [
  { page: "overview", label: "总览", icon: LayoutDashboard },
  { page: "traces", label: "对话诊断", icon: MessagesSquare },
  { page: "users", label: "用户", icon: UsersRound },
  { page: "keys", label: "API Key", icon: KeyRound },
  { page: "ops", label: "操作台账", icon: ClipboardList },
  { page: "prompts", label: "提示词", icon: ScrollText },
  { page: "agents", label: "子智能体", icon: Bot },
  { page: "automation", label: "自动化", icon: Zap },
  { page: "logs", label: "日志", icon: FileText },
];

function Shell() {
  const [page, setPage] = useState<Page>(() => pageFromHash(window.location.hash));
  const [searchOpen, setSearchOpen] = useState(false);

  useEffect(() => {
    function onHashChange() { setPage(pageFromHash(window.location.hash)); }
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setSearchOpen(true);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  function navigate(next: Page) {
    window.location.hash = hashForPage(next);
    setPage(next);
  }

  return <div className="app-shell">
    <aside className="sidebar">
      <div className="brand-lockup sidebar-brand"><div className="brand-mark">S</div><div><strong>SCML</strong><span>Console</span></div></div>
      <nav>{NAV_ITEMS.map((item) => { const Icon = item.icon; return <button className={page === item.page ? "active" : ""} key={item.page} onClick={() => navigate(item.page)}><Icon size={18} />{item.label}</button>; })}</nav>
      <div className="sidebar-footer"><span className="status-dot success" />本地 API · 127.0.0.1</div>
    </aside>
    <main className="main-area">
      <header className="topbar"><button className="command-trigger" onClick={() => setSearchOpen(true)}><Search size={16} />搜索会话、对话或操作<kbd>Ctrl K</kbd></button><span className="topbar-note">写操作全部审计 · 大块按需加载</span></header>
      {page === "overview" ? <OverviewPage onOpenTraces={() => navigate("traces")} /> : null}
      {page === "traces" ? <TracesPage /> : null}
      {page === "users" ? <UsersPage /> : null}
      {page === "keys" ? <KeysPage /> : null}
      {page === "ops" ? <OpsPage /> : null}
      {page === "rules" ? <RulesPage /> : null}
      {page === "prompts" ? <PromptsPage /> : null}
      {page === "agents" ? <AgentsPage /> : null}
      {page === "automation" ? <AutomationPage /> : null}
      {page === "logs" ? <LogsPage /> : null}
    </main>
    <GlobalSearch open={searchOpen} onClose={() => setSearchOpen(false)} onNavigate={navigate} />
  </div>;
}

export default function App() {
  return <AuthProvider><OperationProvider><Shell /></OperationProvider></AuthProvider>;
}
