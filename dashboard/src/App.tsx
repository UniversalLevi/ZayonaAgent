import { useCallback, useEffect, useState } from "react";
import { api, ApiError, type Conversation, type ModelsInfo } from "./api";
import { chatHref, parseRoute, type Route } from "./route";
import ChatView from "./ChatView";
import { ModelsPage, SettingsPage, StatusPage, ToolsPage, ProjectsPage, MemoryPage, SkillsPage, TasksPage, NotificationsPage, McpPage } from "./Pages";

export default function App() {
  const [route, setRoute] = useState<Route>(parseRoute(location.hash));
  const [convs, setConvs] = useState<Conversation[]>([]);
  const [models, setModels] = useState<ModelsInfo | null>(null);
  const [offline, setOffline] = useState<string | null>(null);
  const [open, setOpen] = useState(false);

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

  const navClass = (on: boolean) => `block rounded-md px-2.5 py-1.5 text-sm ${on ? "bg-raised text-ink" : "text-muted hover:bg-raised hover:text-ink"}`;

  return (
    <div className="flex h-full">
      <button className="fixed left-3 top-2.5 z-30 rounded-md border border-line bg-panel px-2.5 py-1 text-sm md:hidden" aria-label="Menu" onClick={() => setOpen(!open)}>☰</button>
      <aside className={`fixed inset-y-0 left-0 z-20 flex w-72 flex-col border-r border-line bg-panel transition-transform md:static md:translate-x-0 ${open ? "translate-x-0" : "-translate-x-full"}`}>
        <div className="flex items-center justify-between px-4 py-3.5 pl-16 md:pl-4">
          <a href="#/" className="text-base font-semibold tracking-tight"><span className="text-accent">Zayona</span></a>
        </div>
        <div className="px-3 pb-2"><a href="#/" className="block rounded-lg border border-line px-3 py-2 text-center text-sm hover:bg-raised">+ New chat</a></div>
        <nav className="flex-1 space-y-0.5 overflow-y-auto px-2 py-1" aria-label="Conversations">
          {offline && <p className="px-2 py-2 text-xs text-red-300">{offline}</p>}
          {!offline && convs.length === 0 && <p className="px-2 py-2 text-xs text-muted">No conversations yet.</p>}
          {convs.map((c) => (
            <div key={c.id} className={`group flex items-center rounded-md ${activeId === c.id ? "bg-raised" : "hover:bg-raised"}`}>
              <a href={chatHref(c.id)} className="min-w-0 flex-1 truncate px-2.5 py-1.5 text-sm" title={c.title}>{c.title}</a>
              <span className="flex pr-1 opacity-0 focus-within:opacity-100 group-hover:opacity-100">
                <button onClick={() => void rename(c)} className="rounded px-1.5 text-xs text-muted hover:text-ink" aria-label={`Rename ${c.title}`}>✎</button>
                <button onClick={() => void remove(c)} className="rounded px-1.5 text-xs text-muted hover:text-red-300" aria-label={`Delete ${c.title}`}>✕</button>
              </span>
            </div>
          ))}
        </nav>
        <nav className="space-y-3 border-t border-line p-2" aria-label="Pages">
          <div>
            <p className="px-2.5 pb-1 pt-1.5 text-[10px] font-semibold uppercase tracking-wide text-muted/70">Agent</p>
            <div className="space-y-0.5">
              <a href="#/models" className={navClass(route.page === "models")}>Models</a>
              <a href="#/projects" className={navClass(route.page === "projects")}>Projects</a>
              <a href="#/tools" className={navClass(route.page === "tools")}>Tools</a>
              <a href="#/memory" className={navClass(route.page === "memory")}>Memory</a>
            </div>
          </div>
          <div>
            <p className="px-2.5 pb-1 pt-1.5 text-[10px] font-semibold uppercase tracking-wide text-muted/70">Automation</p>
            <div className="space-y-0.5">
              <a href="#/skills" className={navClass(route.page === "skills")}>Skills</a>
              <a href="#/tasks" className={navClass(route.page === "tasks")}>Scheduled tasks</a>
              <a href="#/notifications" className={navClass(route.page === "notifications")}>Notifications</a>
              <a href="#/mcp" className={navClass(route.page === "mcp")}>MCP servers</a>
            </div>
          </div>
          <div>
            <p className="px-2.5 pb-1 pt-1.5 text-[10px] font-semibold uppercase tracking-wide text-muted/70">System</p>
            <div className="space-y-0.5">
              <a href="#/status" className={navClass(route.page === "status")}>Status</a>
              <a href="#/settings" className={navClass(route.page === "settings")}>Settings</a>
            </div>
          </div>
        </nav>
      </aside>
      {open && <div className="fixed inset-0 z-10 bg-black/50 md:hidden" onClick={() => setOpen(false)} />}
      <main className="min-w-0 flex-1">
        {route.page === "chat" && <ChatView routeId={route.id} models={models} onChanged={() => void refresh()} />}
        {route.page === "models" && <ModelsPage />}
        {route.page === "projects" && <ProjectsPage />}
        {route.page === "tools" && <ToolsPage />}
        {route.page === "memory" && <MemoryPage />}
        {route.page === "skills" && <SkillsPage />}
        {route.page === "tasks" && <TasksPage />}
        {route.page === "notifications" && <NotificationsPage />}
        {route.page === "mcp" && <McpPage />}
        {route.page === "status" && <StatusPage />}
        {route.page === "settings" && <SettingsPage />}
      </main>
    </div>
  );
}
