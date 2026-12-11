import { useCallback, useEffect, useState } from "react";
import { api, ApiError, type Conversation, type ModelsInfo } from "./api";
import { chatHref, parseRoute, type Route } from "./route";
import ChatView from "./ChatView";
import {
  ModelsPage, SettingsPage, StatusPage, ToolsPage, ProjectsPage, MemoryPage, SkillsPage,
  TasksPage, NotificationsPage, McpPage, OverviewPage, FilesystemPage, BrowserPage,
} from "./Pages";

const NAV_GROUPS: { label: string; items: { page: Route["page"]; label: string }[] }[] = [
  { label: "Workspace", items: [
    { page: "projects", label: "Projects" },
    { page: "filesystem", label: "Filesystem" },
    { page: "memory", label: "Memory" },
    { page: "tools", label: "Tools" },
  ] },
  { label: "Automation", items: [
    { page: "skills", label: "Skills" },
    { page: "mcp", label: "MCP integrations" },
    { page: "browser", label: "Browser" },
    { page: "tasks", label: "Scheduled tasks" },
    { page: "notifications", label: "Notifications" },
  ] },
  { label: "System", items: [
    { page: "models", label: "Models" },
    { page: "status", label: "Status" },
    { page: "settings", label: "Settings" },
  ] },
];

export default function App() {
  const [route, setRoute] = useState<Route>(parseRoute(location.hash));
  const [convs, setConvs] = useState<Conversation[]>([]);
  const [models, setModels] = useState<ModelsInfo | null>(null);
  const [offline, setOffline] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(() => {
    try { return localStorage.getItem("zayona.sidebarCollapsed") === "1"; } catch { return false; }
  });

  const refresh = useCallback(async () => {
    try { setConvs(await api.conversations()); setOffline(null); }
    catch (e) { setOffline(e instanceof ApiError ? e.message : "Backend unreachable."); }
  }, []);

  useEffect(() => {
    const on = () => { setRoute(parseRoute(location.hash)); setOpen(false); };
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  useEffect(() => {
    void refresh();
    api.models().then(setModels).catch(() => {});
    api.loadModel().catch(() => {});   // warm the model up so the first reply is fast
  }, [refresh]);

  const toggleCollapsed = () => {
    setCollapsed((c) => {
      const next = !c;
      try { localStorage.setItem("zayona.sidebarCollapsed", next ? "1" : "0"); } catch { /* ignore */ }
      return next;
    });
  };

  const activeId = route.page === "chat" ? route.id : null;
  const rename = async (c: Conversation) => {
    const t = window.prompt("Rename conversation", c.title)?.trim();
    if (t && t !== c.title) { try { await api.update(c.id, { title: t }); } catch { /* shown on reload */ } void refresh(); }
  };
  const remove = async (c: Conversation) => {
    if (!window.confirm(`Delete "${c.title}" and all its messages?`)) return;
    try { await api.remove(c.id); } catch { /* ignore */ }
    if (activeId === c.id) location.hash = chatHref(null);
    void refresh();
  };

  const navClass = (on: boolean) =>
    `flex items-center gap-2 rounded-lg px-2.5 py-1.5 text-sm transition-colors ${on ? "glass-raised text-ink shadow-[inset_0_0_0_1px_var(--color-line)]" : "text-muted hover:bg-raised/70 hover:text-ink"}`;

  return (
    <div className="flex h-full">
      <button className="fixed left-3 top-2.5 z-30 rounded-md border border-line bg-panel/90 px-2.5 py-1 text-sm backdrop-blur md:hidden" aria-label="Menu" onClick={() => setOpen(!open)}>☰</button>
      <aside
        className={`fixed inset-y-0 left-0 z-20 flex flex-col border-r border-line bg-panel/95 backdrop-blur transition-[transform,width] duration-200 md:static md:translate-x-0
          ${open ? "translate-x-0" : "-translate-x-full"} ${collapsed ? "w-[72px]" : "w-72"}`}
      >
        <div className="flex items-center justify-between px-4 py-3.5 pl-16 md:pl-4">
          <a href="#/" className={`flex items-center gap-2 text-base font-semibold tracking-tight ${collapsed ? "md:hidden" : ""}`}>
            <span className="inline-block h-2 w-2 rounded-full bg-accent shadow-[0_0_8px_var(--color-accent)]" />
            <span className="text-accent">Zayona</span>
          </a>
          <button onClick={toggleCollapsed} className="hidden rounded-md p-1 text-muted hover:bg-raised hover:text-ink md:block" aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"} title={collapsed ? "Expand" : "Collapse"}>
            <span className={`inline-block transition-transform ${collapsed ? "rotate-180" : ""}`}>⟨⟨</span>
          </button>
        </div>

        <div className="px-3 pb-2">
          <a href={chatHref(null)} className="block rounded-lg border border-line bg-raised/40 px-3 py-2 text-center text-sm hover:border-accent/40 hover:bg-raised glow-accent" title="New chat">
            <span className={collapsed ? "md:hidden" : ""}>+ New chat</span>
            <span className={`hidden ${collapsed ? "md:inline" : ""}`}>+</span>
          </a>
        </div>

        <nav className={`flex-1 space-y-0.5 overflow-y-auto px-2 py-1 ${collapsed ? "md:hidden" : ""}`} aria-label="Conversations">
          {offline && <p className="px-2 py-2 text-xs text-red-300">{offline}</p>}
          {!offline && convs.length === 0 && <p className="px-2 py-2 text-xs text-muted">No conversations yet.</p>}
          {convs.map((c) => (
            <div key={c.id} className={`group flex items-center rounded-md ${activeId === c.id ? "bg-raised" : "hover:bg-raised/70"}`}>
              <a href={chatHref(c.id)} className="min-w-0 flex-1 truncate px-2.5 py-1.5 text-sm" title={c.title}>{c.title}</a>
              <span className="flex pr-1 opacity-0 focus-within:opacity-100 group-hover:opacity-100">
                <button onClick={() => void rename(c)} className="rounded px-1.5 text-xs text-muted hover:text-ink" aria-label={`Rename ${c.title}`}>✎</button>
                <button onClick={() => void remove(c)} className="rounded px-1.5 text-xs text-muted hover:text-red-300" aria-label={`Delete ${c.title}`}>✕</button>
              </span>
            </div>
          ))}
        </nav>

        <nav className="space-y-3 overflow-y-auto border-t border-line p-2" aria-label="Pages">
          <a href="#/" className={navClass(route.page === "overview")} title="Overview">
            <span aria-hidden>◆</span><span className={collapsed ? "md:hidden" : ""}>Overview</span>
          </a>
          {NAV_GROUPS.map((g) => (
            <div key={g.label}>
              <p className={`px-2.5 pb-1 pt-1.5 text-[10px] font-semibold uppercase tracking-wide text-muted/70 ${collapsed ? "md:hidden" : ""}`}>{g.label}</p>
              <div className="space-y-0.5">
                {g.items.map((it) => (
                  <a key={it.page} href={`#/${it.page}`} className={navClass(route.page === it.page)} title={it.label}>
                    <span className={collapsed ? "md:hidden" : "truncate"}>{it.label}</span>
                  </a>
                ))}
              </div>
            </div>
          ))}
        </nav>
      </aside>
      {open && <div className="fixed inset-0 z-10 bg-black/60 backdrop-blur-sm md:hidden" onClick={() => setOpen(false)} />}
      <main className="min-w-0 flex-1 overflow-y-auto">
        {route.page === "overview" && <OverviewPage conversations={convs} />}
        {route.page === "chat" && <ChatView routeId={route.id} models={models} onChanged={() => void refresh()} />}
        {route.page === "models" && <ModelsPage />}
        {route.page === "projects" && <ProjectsPage />}
        {route.page === "tools" && <ToolsPage />}
        {route.page === "memory" && <MemoryPage />}
        {route.page === "skills" && <SkillsPage />}
        {route.page === "tasks" && <TasksPage />}
        {route.page === "notifications" && <NotificationsPage />}
        {route.page === "mcp" && <McpPage />}
        {route.page === "filesystem" && <FilesystemPage />}
        {route.page === "browser" && <BrowserPage />}
        {route.page === "status" && <StatusPage />}
        {route.page === "settings" && <SettingsPage />}
      </main>
    </div>
  );
}
