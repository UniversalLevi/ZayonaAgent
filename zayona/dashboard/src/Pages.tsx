import { useCallback, useEffect, useState } from "react";
import { api, ApiError, type Health, type MemoryEntry, type ModelsInfo, type ProjectList, type ToolInfo } from "./api";
import { formatSize, formatUptime } from "./route";

function usePoll<T>(fn: () => Promise<T>, ms: number) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const refresh = useCallback(async () => {
    try { setData(await fn()); setError(null); }
    catch (e) { setError(e instanceof ApiError ? e.message : "Request failed."); }
  }, [fn]);
  useEffect(() => { void refresh(); if (!ms) return; const t = setInterval(() => void refresh(), ms); return () => clearInterval(t); }, [refresh, ms]);
  return { data, error, refresh };
}

const Page = ({ title, children }: { title: string; children: React.ReactNode }) => (
  <div className="h-full overflow-y-auto"><div className="mx-auto max-w-3xl px-4 py-6 pl-14 md:pl-4">
    <h1 className="mb-5 text-lg font-semibold">{title}</h1>{children}</div></div>
);
const Card = ({ children }: { children: React.ReactNode }) => <div className="rounded-xl border border-line bg-panel p-4">{children}</div>;
const Err = ({ text }: { text: string }) => <p role="alert" className="rounded-md border border-red-500/40 bg-red-500/10 px-3 py-2 text-sm text-red-300">{text}</p>;
const Dot = ({ ok }: { ok: boolean }) => <span className={`mr-2 inline-block h-2 w-2 rounded-full ${ok ? "bg-emerald-400" : "bg-red-400"}`} />;
const Row = ({ k, children }: { k: string; children: React.ReactNode }) => (
  <div className="flex justify-between gap-4 border-b border-line py-2 text-sm last:border-0"><span className="text-muted">{k}</span><span className="text-right">{children}</span></div>
);

export function StatusPage() {
  const { data: h, error, refresh } = usePoll<Health>(api.health, 5000);
  const [msg, setMsg] = useState<string | null>(null);
  const act = async (fn: () => Promise<unknown>, done: string) => {
    setMsg("Working..."); try { await fn(); setMsg(done); } catch (e) { setMsg(e instanceof ApiError ? e.message : "Failed."); } void refresh();
  };
  return (
    <Page title="Status">
      {error && <Err text={error} />}
      {h && <Card>
        <Row k="Backend"><Dot ok={h.status === "ok"} />{h.status} · v{h.version} · up {formatUptime(h.uptime_s)}</Row>
        <Row k="Database"><Dot ok={h.database.ok} />{h.database.ok ? "ok" : "error"}</Row>
        <Row k="Ollama"><Dot ok={h.ollama.available} />{h.ollama.available ? `reachable · ${h.ollama.models.length} model(s)` : h.ollama.error ?? "unavailable"}</Row>
        <Row k="Default model"><Dot ok={h.ollama.default_model_installed} />{h.ollama.default_model}{h.ollama.default_model_installed ? "" : " (not installed)"}</Row>
      </Card>}
      <div className="mt-4 flex flex-wrap gap-2">
        <button onClick={() => void act(() => api.loadModel(), "Model loaded into memory.")} className="rounded-lg border border-line px-3 py-1.5 text-sm hover:bg-raised">Load model</button>
        <button onClick={() => void act(() => api.unloadModel(), "Model unloaded from memory.")} className="rounded-lg border border-line px-3 py-1.5 text-sm hover:bg-raised">Unload model</button>
      </div>
      {msg && <p className="mt-3 text-sm text-muted">{msg}</p>}
    </Page>
  );
}

export function ModelsPage() {
  const { data, error } = usePoll<ModelsInfo>(api.models, 0);
  return (
    <Page title="Models">
      {error && <Err text={error} />}
      {data && <Card>{data.models.length === 0 ? <p className="text-sm text-muted">No models installed. Run: ollama pull {data.default_model}</p>
        : data.models.map((m) => <Row key={m.name} k={m.name}>{formatSize(m.size_bytes)}{m.name === data.default_model && <span className="ml-2 rounded bg-accent/15 px-1.5 py-0.5 text-xs text-accent">default</span>}</Row>)}</Card>}
    </Page>
  );
}

export function SettingsPage() {
  const { data, error } = usePoll<Record<string, unknown>>(api.config, 0);
  return (
    <Page title="Settings">
      <p className="mb-4 text-sm text-muted">Read-only. Change values with environment variables (ZAYONA_*) or the .env file, then restart the backend.</p>
      {error && <Err text={error} />}
      {data && <Card>{Object.entries(data).map(([k, v]) => <Row key={k} k={`ZAYONA_${k.toUpperCase()}`}><span className="break-all font-mono text-xs">{String(v)}</span></Row>)}</Card>}
    </Page>
  );
}

export function ToolsPage() {
  const { data, error } = usePoll<ToolInfo[]>(api.tools, 0);
  return (
    <Page title="Tools">
      <p className="mb-4 text-sm text-muted">What the agent can do when Tools is switched on in a chat. Anything other than reading asks for your approval every time. File tools only touch the workspace folder.</p>
      {error && <Err text={error} />}
      {data && <Card>{data.map((t) => (
        <Row key={t.name} k={t.name}>
          <span className="text-muted">{t.description}</span>
          <span className={`ml-2 rounded px-1.5 py-0.5 text-xs ${t.requires_approval ? "bg-amber-400/15 text-amber-300" : "bg-emerald-400/15 text-emerald-300"}`}>{t.category}{t.requires_approval ? " · asks first" : ""}</span>
        </Row>
      ))}</Card>}
    </Page>
  );
}

export function ProjectsPage() {
  const { data, error, refresh } = usePoll<ProjectList>(api.projects, 0);
  const [path, setPath] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const act = async (fn: () => Promise<unknown>) => {
    setMsg(null);
    try { await fn(); setPath(""); } catch (e) { setMsg(e instanceof ApiError ? e.message : "Failed."); }
    void refresh();
  };
  return (
    <Page title="Projects">
      <p className="mb-4 text-sm text-muted">The folder the agent's file and developer tools work in. Only you can change this; the model cannot. Changes are backed up in <code>.zayona-backups</code> inside the project.</p>
      {error && <Err text={error} />}
      {data && <Card>{data.projects.map((p) => (
        <Row key={p.name} k={p.name}>
          <span className="break-all font-mono text-xs">{p.path}</span>
          {p.active ? <span className="ml-2 rounded bg-accent/15 px-1.5 py-0.5 text-xs text-accent">active</span>
            : <button onClick={() => void act(() => api.useProject(p.name))} className="ml-2 rounded border border-line px-1.5 py-0.5 text-xs hover:bg-raised">Use</button>}
          {p.name !== "default" && <button onClick={() => { if (window.confirm(`Forget project "${p.name}"? Its folder is not touched.`)) void act(() => api.removeProject(p.name)); }} className="ml-1 rounded px-1.5 py-0.5 text-xs text-muted hover:text-red-300">Remove</button>}
        </Row>
      ))}</Card>}
      <form className="mt-4 flex gap-2" onSubmit={(e) => { e.preventDefault(); if (path.trim()) void act(() => api.addProject(path.trim())); }}>
        <input value={path} onChange={(e) => setPath(e.target.value)} placeholder="Folder path, e.g. C:\\Users\\you\\code\\my-repo" aria-label="Project folder"
          className="min-w-0 flex-1 rounded-lg border border-line bg-panel px-3 py-2 text-sm placeholder:text-muted" />
        <button className="rounded-lg bg-accent px-3 py-2 text-sm font-medium text-bg disabled:opacity-40" disabled={!path.trim()}>Add</button>
      </form>
      {msg && <p role="alert" className="mt-3 text-sm text-red-300">{msg}</p>}
    </Page>
  );
}

export function MemoryPage() {
  const [entries, setEntries] = useState<MemoryEntry[]>([]);
  const [q, setQ] = useState("");
  const [key, setKey] = useState("");
  const [value, setValue] = useState("");
  const [tags, setTags] = useState("");
  const [msg, setMsg] = useState("");

  const load = useCallback((search?: string) => {
    api.memoryList(search || "").then(setEntries).catch(() => setEntries([]));
  }, []);

  useEffect(() => { load(); }, [load]);

  function act(p: Promise<unknown>, ok: string) {
    p.then(() => { setMsg(ok); load(q); }).catch((e: unknown) => setMsg(e instanceof ApiError ? e.message : String(e)));
  }

  return (
    <Page title="Memory">
      <p className="mb-4 text-sm text-muted">Facts and preferences the agent has stored. Each entry is injected into the system prompt so the model can recall it automatically.</p>
      <div className="mb-3 flex gap-2">
        <input value={q} onChange={(e) => { setQ(e.target.value); load(e.target.value); }}
          placeholder="Search…" aria-label="Search memories"
          className="min-w-0 flex-1 rounded-lg border border-line bg-panel px-3 py-2 text-sm placeholder:text-muted" />
      </div>
      {entries.length === 0 && <p className="text-sm text-muted">No memories stored yet.</p>}
      {entries.length > 0 && (
        <div className="rounded-lg border border-line divide-y divide-line">
          {entries.map((e) => (
            <div key={e.key} className="flex items-start gap-3 px-3 py-2">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="font-mono text-xs text-accent">{e.key}</span>
                  {e.tags.map((t) => <span key={t} className="rounded bg-raised px-1 py-0.5 text-xs text-muted">{t}</span>)}
                </div>
                <p className="mt-0.5 break-words text-sm">{e.value}</p>
              </div>
              <button onClick={() => { if (window.confirm(`Delete memory "${e.key}"?`)) act(api.memoryDelete(e.key), "Deleted."); }}
                className="shrink-0 rounded px-2 py-1 text-xs text-muted hover:text-red-300">✕</button>
            </div>
          ))}
        </div>
      )}
      <form className="mt-4 grid gap-2" onSubmit={(e) => {
        e.preventDefault();
        if (key.trim() && value.trim()) {
          act(api.memorySet(key.trim(), value.trim(), tags.split(",").map((t) => t.trim()).filter(Boolean)), "Saved.");
          setKey(""); setValue(""); setTags("");
        }
      }}>
        <div className="flex gap-2">
          <input value={key} onChange={(e) => setKey(e.target.value)} placeholder="Key (e.g. user_name)" aria-label="Memory key"
            className="w-48 shrink-0 rounded-lg border border-line bg-panel px-3 py-2 text-sm placeholder:text-muted" />
          <input value={value} onChange={(e) => setValue(e.target.value)} placeholder="Value" aria-label="Memory value"
            className="min-w-0 flex-1 rounded-lg border border-line bg-panel px-3 py-2 text-sm placeholder:text-muted" />
        </div>
        <div className="flex gap-2">
          <input value={tags} onChange={(e) => setTags(e.target.value)} placeholder="Tags (comma-separated, optional)" aria-label="Tags"
            className="min-w-0 flex-1 rounded-lg border border-line bg-panel px-3 py-2 text-sm placeholder:text-muted" />
          <button className="rounded-lg bg-accent px-3 py-2 text-sm font-medium text-bg disabled:opacity-40" disabled={!key.trim() || !value.trim()}>Save</button>
        </div>
      </form>
      {msg && <p role="alert" className="mt-2 text-sm">{msg}</p>}
    </Page>
  );
}
