import { useCallback, useEffect, useState } from "react";
import {
  api, ApiError, type Health, type MemoryEntry, type ModelsInfo, type ProjectList, type ToolInfo,
  type Skill, type ScheduledTask, type Notification, type McpServer, type McpTool,
  type DoctorReport, type DoctorCheck, type Backup, type AutostartInfo,
} from "./api";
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

const CHECK_STYLE: Record<DoctorCheck["status"], string> = {
  ok: "bg-emerald-400/15 text-emerald-300", warn: "bg-amber-400/15 text-amber-300", fail: "bg-red-400/15 text-red-300",
};

function formatBackupSize(bytes: number): string {
  return bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)} GB` : `${(bytes / 1e6).toFixed(1)} MB`;
}

function DoctorSection() {
  const { data, error, refresh } = usePoll<DoctorReport>(api.doctor, 0);
  return (
    <section>
      <h2 className="mb-2 text-sm font-semibold text-muted">Environment checks</h2>
      {error && <Err text={error} />}
      {data && (
        <Card>
          {data.checks.map((c) => (
            <div key={c.name} className="border-b border-line py-2 text-sm last:border-0">
              <div className="flex items-center justify-between gap-4">
                <span className="text-muted">{c.name}</span>
                <span className="flex items-center gap-2 text-right">
                  <span className={`rounded px-1.5 py-0.5 text-xs uppercase ${CHECK_STYLE[c.status]}`}>{c.status}</span>
                  {c.detail}
                </span>
              </div>
              {c.hint && c.status !== "ok" && <p className="mt-1 text-xs text-muted">→ {c.hint}</p>}
            </div>
          ))}
        </Card>
      )}
      <button onClick={() => void refresh()} className="mt-2 rounded-md border border-line px-2.5 py-1 text-xs text-muted hover:bg-raised hover:text-ink">Recheck</button>
    </section>
  );
}

function BackupsSection() {
  const { data, error, refresh } = usePoll<Backup[]>(api.backups, 0);
  const [msg, setMsg] = useState<string | null>(null);
  const create = async () => {
    setMsg("Creating backup...");
    try { const b = await api.createBackup(); setMsg(`Backup created: ${b.name} (${formatBackupSize(b.size_bytes)}).`); }
    catch (e) { setMsg(e instanceof ApiError ? e.message : "Failed to create a backup."); }
    void refresh();
  };
  return (
    <section>
      <h2 className="mb-2 text-sm font-semibold text-muted">Backups</h2>
      <p className="mb-3 text-xs text-muted">
        A backup snapshots the database, workspace and .env into one file under <code>data/backups/</code>.
        To restore one, stop the backend and run <code>zayona restore &lt;file&gt;</code> from a terminal — restoring
        replaces the live database, which only the CLI can do safely.
      </p>
      {error && <Err text={error} />}
      {data && data.length === 0 && <p className="text-sm text-muted">No backups yet.</p>}
      {data && data.length > 0 && (
        <Card>{data.map((b) => (
          <Row key={b.name} k={b.name}>{formatBackupSize(b.size_bytes)} · {new Date(b.created_at).toLocaleString()}</Row>
        ))}</Card>
      )}
      <button onClick={() => void create()} className="mt-2 rounded-md border border-line px-2.5 py-1 text-xs text-muted hover:bg-raised hover:text-ink">Create backup now</button>
      {msg && <p className="mt-2 text-xs text-muted">{msg}</p>}
    </section>
  );
}

function AutostartSection() {
  const { data, error, refresh } = usePoll<AutostartInfo>(api.autostart, 0);
  const [msg, setMsg] = useState<string | null>(null);
  const toggle = async (enable: boolean) => {
    setMsg("Working...");
    try { const r = enable ? await api.autostartEnable() : await api.autostartDisable(); setMsg(r.message); }
    catch (e) { setMsg(e instanceof ApiError ? e.message : "Failed."); }
    void refresh();
  };
  return (
    <section>
      <h2 className="mb-2 text-sm font-semibold text-muted">Autostart</h2>
      <p className="mb-3 text-xs text-muted">Start the Zayona backend automatically when you log in to Windows (Task Scheduler). It never starts a second copy if one is already running.</p>
      {error && <Err text={error} />}
      {data && !data.supported && <p className="text-sm text-muted">{data.message}</p>}
      {data && data.supported && (
        <Card>
          <Row k="Status"><Dot ok={data.status === "enabled"} />{data.status}</Row>
        </Card>
      )}
      {data && data.supported && (
        <div className="mt-2 flex gap-2">
          <button onClick={() => void toggle(true)} disabled={data.status === "enabled"} className="rounded-md border border-line px-2.5 py-1 text-xs text-muted hover:bg-raised hover:text-ink disabled:opacity-40">Enable</button>
          <button onClick={() => void toggle(false)} disabled={data.status === "disabled"} className="rounded-md border border-line px-2.5 py-1 text-xs text-muted hover:bg-raised hover:text-ink disabled:opacity-40">Disable</button>
        </div>
      )}
      {msg && <p className="mt-2 text-xs text-muted">{msg}</p>}
    </section>
  );
}

function ConfigSection() {
  const { data, error } = usePoll<Record<string, unknown>>(api.config, 0);
  const [open, setOpen] = useState(false);
  return (
    <section>
      <button onClick={() => setOpen(!open)} className="mb-2 flex items-center gap-1.5 text-sm font-semibold text-muted hover:text-ink">
        <span className={`inline-block transition-transform ${open ? "rotate-90" : ""}`}>›</span> Configuration (ZAYONA_* env vars)
      </button>
      {open && <>
        <p className="mb-3 text-xs text-muted">Read-only. Change values with environment variables or the .env file, then restart the backend.</p>
        {error && <Err text={error} />}
        {data && <Card>{Object.entries(data).map(([k, v]) => <Row key={k} k={`ZAYONA_${k.toUpperCase()}`}><span className="break-all font-mono text-xs">{String(v)}</span></Row>)}</Card>}
      </>}
    </section>
  );
}

export function SettingsPage() {
  return (
    <Page title="Settings">
      <div className="space-y-6">
        <DoctorSection />
        <BackupsSection />
        <AutostartSection />
        <ConfigSection />
      </div>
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
                  {e.has_embedding && <span className="rounded bg-cyan-400/15 px-1 py-0.5 text-xs text-cyan-300" title="Findable by meaning, not just keywords">semantic</span>}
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

export function SkillsPage() {
  const [skills, setSkills] = useState<Skill[]>([]);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [prompt, setPrompt] = useState("");
  const [msg, setMsg] = useState("");

  const load = useCallback(() => {
    api.skills().then(setSkills).catch(() => setSkills([]));
  }, []);
  useEffect(() => { load(); }, [load]);

  function act(p: Promise<unknown>, ok: string) {
    p.then(() => { setMsg(ok); load(); }).catch((e: unknown) => setMsg(e instanceof ApiError ? e.message : String(e)));
  }

  return (
    <Page title="Skills">
      <p className="mb-4 text-sm text-muted">Reusable prompt templates. Ask the agent to "use skill &lt;name&gt;" or set a scheduled task to run one.</p>
      {skills.length === 0 && <p className="text-sm text-muted">No skills saved yet.</p>}
      {skills.length > 0 && (
        <div className="rounded-lg border border-line divide-y divide-line">
          {skills.map((s) => (
            <div key={s.id} className="flex items-start gap-3 px-3 py-2">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="font-mono text-xs text-accent">{s.name}</span>
                  {s.description && <span className="text-xs text-muted">{s.description}</span>}
                </div>
                <p className="mt-0.5 break-words text-sm text-muted">{s.prompt}</p>
              </div>
              <button onClick={() => { if (window.confirm(`Delete skill "${s.name}"?`)) act(api.deleteSkill(s.id), "Deleted."); }}
                className="shrink-0 rounded px-2 py-1 text-xs text-muted hover:text-red-300">✕</button>
            </div>
          ))}
        </div>
      )}
      <form className="mt-4 grid gap-2" onSubmit={(e) => {
        e.preventDefault();
        if (name.trim() && prompt.trim()) {
          act(api.createSkill({ name: name.trim(), prompt: prompt.trim(), description: description.trim() }), "Saved.");
          setName(""); setDescription(""); setPrompt("");
        }
      }}>
        <div className="flex gap-2">
          <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Name (e.g. daily-standup)" aria-label="Skill name"
            className="w-56 shrink-0 rounded-lg border border-line bg-panel px-3 py-2 text-sm placeholder:text-muted" />
          <input value={description} onChange={(e) => setDescription(e.target.value)} placeholder="Description (optional)" aria-label="Skill description"
            className="min-w-0 flex-1 rounded-lg border border-line bg-panel px-3 py-2 text-sm placeholder:text-muted" />
        </div>
        <textarea value={prompt} onChange={(e) => setPrompt(e.target.value)} placeholder="Instructions the agent should follow when this skill is loaded"
          aria-label="Skill prompt" rows={3}
          className="w-full rounded-lg border border-line bg-panel px-3 py-2 text-sm placeholder:text-muted" />
        <button className="w-fit rounded-lg bg-accent px-3 py-2 text-sm font-medium text-bg disabled:opacity-40" disabled={!name.trim() || !prompt.trim()}>Save</button>
      </form>
      {msg && <p role="alert" className="mt-2 text-sm">{msg}</p>}
    </Page>
  );
}

export function TasksPage() {
  const [tasks, setTasks] = useState<ScheduledTask[]>([]);
  const [skills, setSkills] = useState<Skill[]>([]);
  const [name, setName] = useState("");
  const [prompt, setPrompt] = useState("");
  const [scheduleType, setScheduleType] = useState<"interval" | "daily">("interval");
  const [intervalS, setIntervalS] = useState("3600");
  const [timeOfDay, setTimeOfDay] = useState("09:00");
  const [msg, setMsg] = useState("");

  const load = useCallback(() => {
    api.tasks().then(setTasks).catch(() => setTasks([]));
    api.skills().then(setSkills).catch(() => setSkills([]));
  }, []);
  useEffect(() => { load(); const t = setInterval(load, 10000); return () => clearInterval(t); }, [load]);

  function act(p: Promise<unknown>, ok: string) {
    p.then(() => { setMsg(ok); load(); }).catch((e: unknown) => setMsg(e instanceof ApiError ? e.message : String(e)));
  }

  return (
    <Page title="Scheduled tasks">
      <p className="mb-4 text-sm text-muted">Fire an agent prompt automatically. A scheduled run has no one to approve its actions, so write-tools and commands are auto-denied — keep scheduled prompts read-only (summaries, checks, reports).</p>
      {tasks.length === 0 && <p className="text-sm text-muted">No scheduled tasks yet.</p>}
      {tasks.length > 0 && (
        <div className="rounded-lg border border-line divide-y divide-line">
          {tasks.map((t) => (
            <div key={t.id} className="flex items-start gap-3 px-3 py-2">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className={`inline-block h-2 w-2 rounded-full ${t.enabled ? "bg-emerald-400" : "bg-muted"}`} />
                  <span className="font-mono text-xs text-accent">{t.name}</span>
                  <span className="text-xs text-muted">
                    {t.schedule_type === "interval" ? `every ${t.interval_s}s` : t.schedule_type === "daily" ? `daily at ${t.time_of_day}` : `once at ${t.run_at}`}
                  </span>
                  {t.last_status && <span className={`rounded px-1.5 py-0.5 text-xs ${t.last_status === "completed" ? "bg-emerald-400/15 text-emerald-300" : "bg-red-400/15 text-red-300"}`}>{t.last_status}</span>}
                </div>
                <p className="mt-0.5 break-words text-sm text-muted">{t.prompt}</p>
                {t.last_result && <p className="mt-0.5 break-words text-xs text-muted">Last: {t.last_result}</p>}
              </div>
              <div className="flex shrink-0 gap-1">
                <button onClick={() => act(api.updateTask(t.id, { enabled: !t.enabled }), t.enabled ? "Disabled." : "Enabled.")}
                  className="rounded px-2 py-1 text-xs text-muted hover:text-accent">{t.enabled ? "Pause" : "Resume"}</button>
                <button onClick={() => { if (window.confirm(`Delete task "${t.name}"?`)) act(api.deleteTask(t.id), "Deleted."); }}
                  className="rounded px-2 py-1 text-xs text-muted hover:text-red-300">✕</button>
              </div>
            </div>
          ))}
        </div>
      )}
      <form className="mt-4 grid gap-2" onSubmit={(e) => {
        e.preventDefault();
        if (!name.trim() || !prompt.trim()) return;
        act(api.createTask({
          name: name.trim(), prompt: prompt.trim(), schedule_type: scheduleType,
          interval_s: scheduleType === "interval" ? Number(intervalS) || 3600 : null,
          time_of_day: scheduleType === "daily" ? timeOfDay : null,
        }), "Scheduled.");
        setName(""); setPrompt("");
      }}>
        <div className="flex gap-2">
          <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Name" aria-label="Task name"
            className="w-48 shrink-0 rounded-lg border border-line bg-panel px-3 py-2 text-sm placeholder:text-muted" />
          <select value={scheduleType} onChange={(e) => setScheduleType(e.target.value as "interval" | "daily")} aria-label="Schedule type"
            className="rounded-lg border border-line bg-panel px-3 py-2 text-sm">
            <option value="interval">Every N seconds</option>
            <option value="daily">Daily at</option>
          </select>
          {scheduleType === "interval"
            ? <input value={intervalS} onChange={(e) => setIntervalS(e.target.value)} placeholder="3600" aria-label="Interval seconds" type="number"
                className="w-28 rounded-lg border border-line bg-panel px-3 py-2 text-sm placeholder:text-muted" />
            : <input value={timeOfDay} onChange={(e) => setTimeOfDay(e.target.value)} placeholder="09:00" aria-label="Time of day" type="time"
                className="w-32 rounded-lg border border-line bg-panel px-3 py-2 text-sm placeholder:text-muted" />}
        </div>
        <textarea value={prompt} onChange={(e) => setPrompt(e.target.value)} placeholder="What should the agent do? (read-only prompts work best)"
          aria-label="Task prompt" rows={2}
          className="w-full rounded-lg border border-line bg-panel px-3 py-2 text-sm placeholder:text-muted" />
        {skills.length > 0 && <p className="text-xs text-muted">Tip: load a skill by naming it in the prompt, e.g. "Use skill {skills[0].name}."</p>}
        <button className="w-fit rounded-lg bg-accent px-3 py-2 text-sm font-medium text-bg disabled:opacity-40" disabled={!name.trim() || !prompt.trim()}>Schedule</button>
      </form>
      {msg && <p role="alert" className="mt-2 text-sm">{msg}</p>}
    </Page>
  );
}

export function NotificationsPage() {
  const [notes, setNotes] = useState<Notification[]>([]);

  const load = useCallback(() => {
    api.notifications().then(setNotes).catch(() => setNotes([]));
  }, []);
  useEffect(() => {
    load();
    const t = setInterval(load, 10000);
    return () => clearInterval(t);
  }, [load]);
  useEffect(() => { void api.markAllNotificationsRead(); }, []);

  return (
    <Page title="Notifications">
      <p className="mb-4 text-sm text-muted">Results from scheduled tasks and other background events.</p>
      {notes.length === 0 && <p className="text-sm text-muted">No notifications yet.</p>}
      {notes.length > 0 && (
        <div className="rounded-lg border border-line divide-y divide-line">
          {notes.map((n) => (
            <div key={n.id} className="px-3 py-2">
              <div className="flex items-center gap-2">
                <span className={`rounded px-1.5 py-0.5 text-xs ${n.kind === "task_error" ? "bg-red-400/15 text-red-300" : "bg-emerald-400/15 text-emerald-300"}`}>{n.kind}</span>
                <span className="text-sm font-medium">{n.title}</span>
                <span className="ml-auto text-xs text-muted">{new Date(n.created_at).toLocaleString()}</span>
              </div>
              {n.body && <p className="mt-0.5 break-words text-sm text-muted">{n.body}</p>}
            </div>
          ))}
        </div>
      )}
    </Page>
  );
}

function statusColor(status: McpServer["status"]): string {
  if (status === "connected") return "bg-emerald-400/15 text-emerald-300";
  if (status === "error") return "bg-red-400/15 text-red-300";
  return "bg-raised text-muted";
}

export function McpPage() {
  const [servers, setServers] = useState<McpServer[]>([]);
  const [toolsByServer, setToolsByServer] = useState<Record<string, McpTool[]>>({});
  const [name, setName] = useState("");
  const [command, setCommand] = useState("");
  const [args, setArgs] = useState("");
  const [msg, setMsg] = useState("");

  const load = useCallback(() => {
    api.mcpServers().then((list) => {
      setServers(list);
      list.filter((s) => s.status === "connected").forEach((s) => {
        api.mcpServerTools(s.id).then((tools) => setToolsByServer((prev) => ({ ...prev, [s.id]: tools }))).catch(() => {});
      });
    }).catch(() => setServers([]));
  }, []);
  useEffect(() => { load(); const t = setInterval(load, 8000); return () => clearInterval(t); }, [load]);

  function act(p: Promise<unknown>, ok: string) {
    p.then(() => { setMsg(ok); load(); }).catch((e: unknown) => setMsg(e instanceof ApiError ? e.message : String(e)));
  }

  return (
    <Page title="MCP servers">
      <p className="mb-4 text-sm text-muted">
        Connect external MCP (Model Context Protocol) servers to give the agent more tools — launched as
        subprocesses over stdio, so anything you add here runs on your machine with your permissions. Every
        MCP tool call always asks for your approval first, since it's code you didn't write.
      </p>
      {servers.length === 0 && <p className="text-sm text-muted">No MCP servers connected yet.</p>}
      {servers.length > 0 && (
        <div className="rounded-lg border border-line divide-y divide-line">
          {servers.map((s) => (
            <div key={s.id} className="px-3 py-2">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-mono text-xs text-accent">{s.name}</span>
                <span className={`rounded px-1.5 py-0.5 text-xs ${statusColor(s.status)}`}>{s.status}</span>
                <span className="text-xs text-muted">{[s.command, ...s.args].join(" ")}</span>
                <div className="ml-auto flex gap-1">
                  <button onClick={() => act(api.reconnectMcpServer(s.id), "Reconnected.")}
                    className="rounded px-2 py-1 text-xs text-muted hover:text-accent">Reconnect</button>
                  <button onClick={() => act(api.updateMcpServer(s.id, { enabled: !s.enabled }), s.enabled ? "Disabled." : "Enabled.")}
                    className="rounded px-2 py-1 text-xs text-muted hover:text-accent">{s.enabled ? "Disable" : "Enable"}</button>
                  <button onClick={() => { if (window.confirm(`Remove MCP server "${s.name}"?`)) act(api.deleteMcpServer(s.id), "Removed."); }}
                    className="rounded px-2 py-1 text-xs text-muted hover:text-red-300">✕</button>
                </div>
              </div>
              {s.status === "error" && s.last_error && <p className="mt-1 text-xs text-red-300">{s.last_error}</p>}
              {toolsByServer[s.id] && toolsByServer[s.id].length > 0 && (
                <ul className="mt-1.5 space-y-0.5">
                  {toolsByServer[s.id].map((t) => (
                    <li key={t.name} className="text-xs text-muted">
                      <span className="font-mono text-accent">{t.name}</span> — {t.description}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          ))}
        </div>
      )}
      <form className="mt-4 grid gap-2" onSubmit={(e) => {
        e.preventDefault();
        if (!name.trim() || !command.trim()) return;
        act(api.createMcpServer({ name: name.trim(), command: command.trim(), args: args.split(" ").map((a) => a.trim()).filter(Boolean) }), "Connecting…");
        setName(""); setCommand(""); setArgs("");
      }}>
        <div className="flex gap-2">
          <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Name" aria-label="Server name"
            className="w-40 shrink-0 rounded-lg border border-line bg-panel px-3 py-2 text-sm placeholder:text-muted" />
          <input value={command} onChange={(e) => setCommand(e.target.value)} placeholder="Command (e.g. python, npx)" aria-label="Command"
            className="w-48 shrink-0 rounded-lg border border-line bg-panel px-3 py-2 text-sm placeholder:text-muted" />
          <input value={args} onChange={(e) => setArgs(e.target.value)} placeholder="Arguments (space-separated)" aria-label="Arguments"
            className="min-w-0 flex-1 rounded-lg border border-line bg-panel px-3 py-2 text-sm placeholder:text-muted" />
        </div>
        <button className="w-fit rounded-lg bg-accent px-3 py-2 text-sm font-medium text-bg disabled:opacity-40" disabled={!name.trim() || !command.trim()}>Connect</button>
      </form>
      {msg && <p role="alert" className="mt-2 text-sm">{msg}</p>}
    </Page>
  );
}
