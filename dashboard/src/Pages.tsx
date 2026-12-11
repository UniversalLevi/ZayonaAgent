import { useCallback, useEffect, useState } from "react";
import {
  api, ApiError, type Health, type MemoryEntry, type ModelsInfo, type ProjectList, type ToolInfo,
  type Skill, type ScheduledTask, type Notification, type McpServer, type McpTool,
  type DoctorReport, type DoctorCheck, type Backup, type AutostartInfo, type BrowserSessions,
} from "./api";
import { chatHref, formatSize, formatUptime } from "./route";
import type { Conversation, FileEntry } from "./api";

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

const Page = ({ title, description, actions, children }: { title: string; description?: string; actions?: React.ReactNode; children: React.ReactNode }) => (
  <div className="h-full overflow-y-auto"><div className="mx-auto max-w-4xl animate-in px-4 py-6 pl-14 md:pl-6">
    <div className="mb-5 flex items-start justify-between gap-4">
      <div>
        <h1 className="text-lg font-semibold tracking-tight">{title}</h1>
        {description && <p className="mt-1 text-sm text-muted">{description}</p>}
      </div>
      {actions && <div className="flex shrink-0 gap-2">{actions}</div>}
    </div>
    {children}</div></div>
);
const Card = ({ children, className = "" }: { children: React.ReactNode; className?: string }) => <div className={`glass p-4 ${className}`}>{children}</div>;
const Pill = ({ children, tone = "neutral" }: { children: React.ReactNode; tone?: "neutral" | "ok" | "warn" | "bad" | "accent" }) => {
  const styles = {
    neutral: "bg-raised text-muted", ok: "bg-emerald-400/15 text-emerald-300", warn: "bg-amber-400/15 text-amber-300",
    bad: "bg-red-400/15 text-red-300", accent: "bg-accent/15 text-accent",
  } as const;
  return <span className={`rounded-full px-2 py-0.5 text-xs ${styles[tone]}`}>{children}</span>;
};
const Btn = ({ children, onClick, variant = "default", disabled, title }: { children: React.ReactNode; onClick?: () => void; variant?: "default" | "primary" | "danger"; disabled?: boolean; title?: string }) => {
  const styles = {
    default: "border border-line text-muted hover:border-accent/40 hover:bg-raised hover:text-ink glow-accent",
    primary: "border border-accent/40 bg-accent/10 text-accent hover:bg-accent/20 glow-accent",
    danger: "border border-line text-muted hover:border-red-400/40 hover:bg-red-400/10 hover:text-red-300",
  } as const;
  return <button onClick={onClick} disabled={disabled} title={title} className={`rounded-lg px-3 py-1.5 text-sm transition disabled:cursor-not-allowed disabled:opacity-40 ${styles[variant]}`}>{children}</button>;
};
const Empty = ({ children }: { children: React.ReactNode }) => (
  <div className="glass flex flex-col items-center justify-center gap-1 px-4 py-10 text-center">
    <p className="text-sm text-muted">{children}</p>
  </div>
);
const Spinner = () => <span className="inline-block h-3.5 w-3.5 animate-spin rounded-full border-2 border-line border-t-accent align-[-2px]" aria-hidden />;
const Err = ({ text }: { text: string }) => <p role="alert" className="rounded-md border border-red-500/40 bg-red-500/10 px-3 py-2 text-sm text-red-300">{text}</p>;
const Dot = ({ ok }: { ok: boolean }) => <span className={`mr-2 inline-block h-2 w-2 rounded-full ${ok ? "bg-emerald-400" : "bg-red-400"}`} />;
const Row = ({ k, children }: { k: string; children: React.ReactNode }) => (
  <div className="flex justify-between gap-4 border-b border-line py-2 text-sm last:border-0"><span className="text-muted">{k}</span><span className="text-right">{children}</span></div>
);

export function StatusPage() {
  const { data: h, error, refresh } = usePoll<Health>(api.health, 5000);
  const [msg, setMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const act = async (fn: () => Promise<unknown>, done: string) => {
    setBusy(true); setMsg(null);
    try { await fn(); setMsg(done); } catch (e) { setMsg(e instanceof ApiError ? e.message : "Failed."); }
    setBusy(false); void refresh();
  };
  return (
    <Page title="Status" description="Live health of the backend, database and local model runtime.">
      {error && <Err text={error} />}
      {!h && !error && <Empty><Spinner /> Checking status…</Empty>}
      {h && <Card>
        <Row k="Backend"><Dot ok={h.status === "ok"} />{h.status} · v{h.version} · up {formatUptime(h.uptime_s)}</Row>
        <Row k="Database"><Dot ok={h.database.ok} />{h.database.ok ? "ok" : "error"}</Row>
        <Row k="Ollama"><Dot ok={h.ollama.available} />{h.ollama.available ? `reachable · ${h.ollama.models.length} model(s)` : h.ollama.error ?? "unavailable"}</Row>
        <Row k="Default model"><Dot ok={h.ollama.default_model_installed} />{h.ollama.default_model}{h.ollama.default_model_installed ? "" : " (not installed)"}</Row>
      </Card>}
      <div className="mt-4 flex flex-wrap gap-2">
        <Btn onClick={() => void act(() => api.loadModel(), "Model loaded into memory.")} disabled={busy}>Load model</Btn>
        <Btn onClick={() => void act(() => api.unloadModel(), "Model unloaded from memory.")} disabled={busy}>Unload model</Btn>
      </div>
      {msg && <p className="mt-3 text-sm text-muted">{msg}</p>}
    </Page>
  );
}

export function ModelsPage() {
  const { data, error } = usePoll<ModelsInfo>(api.models, 0);
  return (
    <Page title="Models" description="Models available through your local Ollama install.">
      {error && <Err text={error} />}
      {!data && !error && <Empty><Spinner /> Loading models…</Empty>}
      {data && data.models.length === 0 && <Empty>No models installed. Run: ollama pull {data.default_model}</Empty>}
      {data && data.models.length > 0 && <Card>{data.models.map((m) => (
        <Row key={m.name} k={m.name}>{formatSize(m.size_bytes)}{m.name === data.default_model && <Pill tone="accent">default</Pill>}</Row>
      ))}</Card>}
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
      <div className="mt-2"><Btn onClick={() => void refresh()}>Recheck</Btn></div>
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
      {data && data.length === 0 && <Empty>No backups yet.</Empty>}
      {data && data.length > 0 && (
        <Card>{data.map((b) => (
          <Row key={b.name} k={b.name}>{formatBackupSize(b.size_bytes)} · {new Date(b.created_at).toLocaleString()}</Row>
        ))}</Card>
      )}
      <div className="mt-2"><Btn onClick={() => void create()}>Create backup now</Btn></div>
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
          <Btn onClick={() => void toggle(true)} disabled={data.status === "enabled"}>Enable</Btn>
          <Btn onClick={() => void toggle(false)} disabled={data.status === "disabled"}>Disable</Btn>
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
    <Page title="Tools" description="What the agent can do when Tools is switched on in a chat. Anything other than reading asks for your approval every time. File tools only touch the workspace folder.">
      {error && <Err text={error} />}
      {!data && !error && <Empty><Spinner /> Loading tools…</Empty>}
      {data && data.length === 0 && <Empty>No tools registered.</Empty>}
      {data && data.length > 0 && <Card>{data.map((t) => (
        <Row key={t.name} k={t.name}>
          <span className="text-muted">{t.description}</span>
          <Pill tone={t.requires_approval ? "warn" : "ok"}>{t.category}{t.requires_approval ? " · asks first" : ""}</Pill>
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
    <Page title="Projects" description="The folder the agent's file and developer tools work in. Only you can change this; the model cannot. Changes are backed up in .zayona-backups inside the project.">
      {error && <Err text={error} />}
      {!data && !error && <Empty><Spinner /> Loading projects…</Empty>}
      {data && data.projects.length === 0 && <Empty>No projects yet — add a folder below.</Empty>}
      {data && data.projects.length > 0 && <Card>{data.projects.map((p) => (
        <Row key={p.name} k={p.name}>
          <span className="break-all font-mono text-xs">{p.path}</span>
          {p.active ? <Pill tone="accent">active</Pill>
            : <button onClick={() => void act(() => api.useProject(p.name))} className="ml-2 rounded border border-line px-1.5 py-0.5 text-xs transition-colors hover:border-accent/40 hover:bg-raised">Use</button>}
          {p.name !== "default" && <button onClick={() => { if (window.confirm(`Forget project "${p.name}"? Its folder is not touched.`)) void act(() => api.removeProject(p.name)); }} className="ml-1 rounded px-1.5 py-0.5 text-xs text-muted hover:text-red-300">Remove</button>}
        </Row>
      ))}</Card>}
      <form className="mt-4 flex gap-2" onSubmit={(e) => { e.preventDefault(); if (path.trim()) void act(() => api.addProject(path.trim())); }}>
        <input value={path} onChange={(e) => setPath(e.target.value)} placeholder="Folder path, e.g. C:\\Users\\you\\code\\my-repo" aria-label="Project folder"
          className="glass min-w-0 flex-1 px-3 py-2 text-sm placeholder:text-muted focus:border-accent/50 focus:outline-none" />
        <Btn variant="primary" disabled={!path.trim()}>Add</Btn>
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
    <Page title="Memory" description="Facts and preferences the agent has stored. Each entry is injected into the system prompt so the model can recall it automatically.">
      <div className="mb-3 flex gap-2">
        <input value={q} onChange={(e) => { setQ(e.target.value); load(e.target.value); }}
          placeholder="Search…" aria-label="Search memories"
          className="glass min-w-0 flex-1 px-3 py-2 text-sm placeholder:text-muted focus:border-accent/50 focus:outline-none" />
      </div>
      {entries.length === 0 && <Empty>No memories stored yet.</Empty>}
      {entries.length > 0 && (
        <div className="glass divide-y divide-line">
          {entries.map((e) => (
            <div key={e.key} className="flex items-start gap-3 px-3 py-2">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="font-mono text-xs text-accent">{e.key}</span>
                  {e.tags.map((t) => <Pill key={t}>{t}</Pill>)}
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
            className="glass w-48 shrink-0 px-3 py-2 text-sm placeholder:text-muted focus:border-accent/50 focus:outline-none" />
          <input value={value} onChange={(e) => setValue(e.target.value)} placeholder="Value" aria-label="Memory value"
            className="glass min-w-0 flex-1 px-3 py-2 text-sm placeholder:text-muted focus:border-accent/50 focus:outline-none" />
        </div>
        <div className="flex gap-2">
          <input value={tags} onChange={(e) => setTags(e.target.value)} placeholder="Tags (comma-separated, optional)" aria-label="Tags"
            className="glass min-w-0 flex-1 px-3 py-2 text-sm placeholder:text-muted focus:border-accent/50 focus:outline-none" />
          <Btn variant="primary" disabled={!key.trim() || !value.trim()}>Save</Btn>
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
    <Page title="Skills" description={'Reusable prompt templates. Ask the agent to "use skill <name>" or set a scheduled task to run one.'}>
      {skills.length === 0 && <Empty>No skills saved yet.</Empty>}
      {skills.length > 0 && (
        <div className="glass divide-y divide-line">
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
            className="glass w-56 shrink-0 px-3 py-2 text-sm placeholder:text-muted focus:border-accent/50 focus:outline-none" />
          <input value={description} onChange={(e) => setDescription(e.target.value)} placeholder="Description (optional)" aria-label="Skill description"
            className="glass min-w-0 flex-1 px-3 py-2 text-sm placeholder:text-muted focus:border-accent/50 focus:outline-none" />
        </div>
        <textarea value={prompt} onChange={(e) => setPrompt(e.target.value)} placeholder="Instructions the agent should follow when this skill is loaded"
          aria-label="Skill prompt" rows={3}
          className="glass w-full px-3 py-2 text-sm placeholder:text-muted focus:border-accent/50 focus:outline-none" />
        <Btn variant="primary" disabled={!name.trim() || !prompt.trim()}>Save</Btn>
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
    <Page title="Scheduled tasks" description="Fire an agent prompt automatically. A scheduled run has no one to approve its actions, so write-tools and commands are auto-denied — keep scheduled prompts read-only (summaries, checks, reports).">
      {tasks.length === 0 && <Empty>No scheduled tasks yet.</Empty>}
      {tasks.length > 0 && (
        <div className="glass divide-y divide-line">
          {tasks.map((t) => (
            <div key={t.id} className="flex items-start gap-3 px-3 py-2">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-1.5">
                  <Dot ok={t.enabled} />
                  <span className="font-mono text-xs text-accent">{t.name}</span>
                  <span className="text-xs text-muted">
                    {t.schedule_type === "interval" ? `every ${t.interval_s}s` : t.schedule_type === "daily" ? `daily at ${t.time_of_day}` : `once at ${t.run_at}`}
                  </span>
                  {t.last_status && <Pill tone={t.last_status === "completed" ? "ok" : "bad"}>{t.last_status}</Pill>}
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
            className="glass w-48 shrink-0 px-3 py-2 text-sm placeholder:text-muted focus:border-accent/50 focus:outline-none" />
          <select value={scheduleType} onChange={(e) => setScheduleType(e.target.value as "interval" | "daily")} aria-label="Schedule type"
            className="glass px-3 py-2 text-sm focus:border-accent/50 focus:outline-none">
            <option value="interval">Every N seconds</option>
            <option value="daily">Daily at</option>
          </select>
          {scheduleType === "interval"
            ? <input value={intervalS} onChange={(e) => setIntervalS(e.target.value)} placeholder="3600" aria-label="Interval seconds" type="number"
                className="glass w-28 px-3 py-2 text-sm placeholder:text-muted focus:border-accent/50 focus:outline-none" />
            : <input value={timeOfDay} onChange={(e) => setTimeOfDay(e.target.value)} placeholder="09:00" aria-label="Time of day" type="time"
                className="glass w-32 px-3 py-2 text-sm placeholder:text-muted focus:border-accent/50 focus:outline-none" />}
        </div>
        <textarea value={prompt} onChange={(e) => setPrompt(e.target.value)} placeholder="What should the agent do? (read-only prompts work best)"
          aria-label="Task prompt" rows={2}
          className="glass w-full px-3 py-2 text-sm placeholder:text-muted focus:border-accent/50 focus:outline-none" />
        {skills.length > 0 && <p className="text-xs text-muted">Tip: load a skill by naming it in the prompt, e.g. "Use skill {skills[0].name}."</p>}
        <Btn variant="primary" disabled={!name.trim() || !prompt.trim()}>Schedule</Btn>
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
    <Page title="Notifications" description="Results from scheduled tasks and other background events.">
      {notes.length === 0 && <Empty>No notifications yet.</Empty>}
      {notes.length > 0 && (
        <div className="glass divide-y divide-line">
          {notes.map((n) => (
            <div key={n.id} className="px-3 py-2">
              <div className="flex items-center gap-2">
                <Pill tone={n.kind === "task_error" ? "bad" : "ok"}>{n.kind}</Pill>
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

function statusTone(status: McpServer["status"]): "ok" | "bad" | "neutral" {
  if (status === "connected") return "ok";
  if (status === "error") return "bad";
  return "neutral";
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
    <Page title="MCP servers" description="Connect external MCP (Model Context Protocol) servers to give the agent more tools — launched as subprocesses over stdio, so anything you add here runs on your machine with your permissions. Every MCP tool call always asks for your approval first, since it's code you didn't write.">
      {servers.length === 0 && <Empty>No MCP servers connected yet.</Empty>}
      {servers.length > 0 && (
        <div className="glass divide-y divide-line">
          {servers.map((s) => (
            <div key={s.id} className="px-3 py-2">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-mono text-xs text-accent">{s.name}</span>
                <Pill tone={statusTone(s.status)}>{s.status}</Pill>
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
            className="glass w-40 shrink-0 px-3 py-2 text-sm placeholder:text-muted focus:border-accent/50 focus:outline-none" />
          <input value={command} onChange={(e) => setCommand(e.target.value)} placeholder="Command (e.g. python, npx)" aria-label="Command"
            className="glass w-48 shrink-0 px-3 py-2 text-sm placeholder:text-muted focus:border-accent/50 focus:outline-none" />
          <input value={args} onChange={(e) => setArgs(e.target.value)} placeholder="Arguments (space-separated)" aria-label="Arguments"
            className="glass min-w-0 flex-1 px-3 py-2 text-sm placeholder:text-muted focus:border-accent/50 focus:outline-none" />
        </div>
        <Btn variant="primary" disabled={!name.trim() || !command.trim()}>Connect</Btn>
      </form>
      {msg && <p role="alert" className="mt-2 text-sm">{msg}</p>}
    </Page>
  );
}

// ---------------------------------------------------------------------------
// Overview (home)
// ---------------------------------------------------------------------------

export function OverviewPage({ conversations }: { conversations: Conversation[] }) {
  const { data: doctor } = usePoll<DoctorReport>(api.doctor, 0);
  const { data: models } = usePoll<ModelsInfo>(api.models, 0);
  const { data: tasks } = usePoll<ScheduledTask[]>(api.tasks, 0);
  const { data: notifs } = usePoll<Notification[]>(() => api.notifications(), 0);

  const hour = new Date().getHours();
  const greeting = hour < 5 ? "Still up" : hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening";
  const recent = [...conversations].slice(0, 5);
  const activeTasks = (tasks ?? []).filter((t) => t.enabled);
  const unread = (notifs ?? []).filter((n) => !n.read).slice(0, 5);
  const worstTone = doctor?.worst === "fail" ? "bad" : doctor?.worst === "warn" ? "warn" : "ok";

  return (
    <Page title={`${greeting}.`} description="Your Zayona workstation, at a glance.">
      <div className="grid gap-4 md:grid-cols-3">
        <Card className="md:col-span-2">
          <div className="flex items-center justify-between">
            <div>
              <p className="text-sm text-muted">Active model</p>
              <p className="mt-0.5 text-xl font-semibold">{models?.default_model ?? "—"}</p>
            </div>
            <Pill tone={worstTone as "ok" | "warn" | "bad"}>{doctor ? `system ${doctor.worst}` : "checking…"}</Pill>
          </div>
          <div className="mt-4 flex flex-wrap gap-2">
            <a href={chatHref(null)}><Btn variant="primary">+ New chat</Btn></a>
            <a href="#/models"><Btn>Switch model</Btn></a>
            <a href="#/settings"><Btn>Environment checks</Btn></a>
          </div>
        </Card>
        <Card>
          <p className="mb-2 text-sm text-muted">Quick actions</p>
          <div className="flex flex-col gap-1.5">
            <a href="#/skills" className="rounded-md px-2 py-1 text-sm hover:bg-raised">Run a skill →</a>
            <a href="#/tasks" className="rounded-md px-2 py-1 text-sm hover:bg-raised">Schedule a task →</a>
            <a href="#/mcp" className="rounded-md px-2 py-1 text-sm hover:bg-raised">Connect an MCP server →</a>
            <a href="#/filesystem" className="rounded-md px-2 py-1 text-sm hover:bg-raised">Browse workspace files →</a>
          </div>
        </Card>
      </div>

      <div className="mt-4 grid gap-4 md:grid-cols-2">
        <Card>
          <p className="mb-2 text-sm font-medium">Recent conversations</p>
          {recent.length === 0 && <p className="text-sm text-muted">No conversations yet — start one above.</p>}
          {recent.map((c) => (
            <a key={c.id} href={chatHref(c.id)} className="block truncate rounded-md px-2 py-1.5 text-sm hover:bg-raised" title={c.title}>{c.title}</a>
          ))}
        </Card>
        <Card>
          <p className="mb-2 text-sm font-medium">Active automations</p>
          {activeTasks.length === 0 && <p className="text-sm text-muted">No scheduled tasks enabled. <a href="#/tasks" className="text-accent hover:underline">Create one</a>.</p>}
          {activeTasks.slice(0, 5).map((t) => (
            <div key={t.id} className="flex items-center justify-between gap-2 rounded-md px-2 py-1.5 text-sm">
              <span className="truncate">{t.name}</span>
              <Pill tone="accent">{t.schedule_type}</Pill>
            </div>
          ))}
        </Card>
      </div>

      <div className="mt-4">
        <Card>
          <p className="mb-2 text-sm font-medium">Recent notifications</p>
          {unread.length === 0 && <p className="text-sm text-muted">Nothing new.</p>}
          {unread.map((n) => (
            <div key={n.id} className="border-b border-line py-2 text-sm last:border-0">
              <p className="font-medium">{n.title}</p>
              <p className="text-muted">{n.body}</p>
            </div>
          ))}
        </Card>
      </div>
    </Page>
  );
}

// ---------------------------------------------------------------------------
// Filesystem
// ---------------------------------------------------------------------------

function formatEntrySize(size: number | null): string {
  if (size == null) return "";
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

export function FilesystemPage() {
  const [path, setPath] = useState("");
  const [entries, setEntries] = useState<FileEntry[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<{ path: string; content: string } | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);

  const load = useCallback(async (p: string) => {
    setError(null); setSelected(null); setFileError(null);
    try { setEntries((await api.fileTree(p)).entries); setPath(p); }
    catch (e) { setError(e instanceof ApiError ? e.message : "Could not list that folder."); }
  }, []);
  useEffect(() => { void load(""); }, [load]);

  const open = async (entry: FileEntry, base: string) => {
    const full = base ? `${base}/${entry.name}` : entry.name;
    if (entry.is_dir) { void load(full); return; }
    setFileError(null); setSelected(null);
    try { setSelected(await api.fileContent(full)); }
    catch (e) { setFileError(e instanceof ApiError ? e.message : "Could not open that file."); }
  };

  const crumbs = path ? path.split("/") : [];

  return (
    <Page title="Filesystem" description="Browse the active project's workspace — the same folder the agent's file tools can read and edit.">
      <div className="mb-3 flex flex-wrap items-center gap-1 text-sm text-muted">
        <button onClick={() => void load("")} className="rounded px-1.5 py-0.5 hover:bg-raised hover:text-ink">workspace</button>
        {crumbs.map((part, i) => (
          <span key={i} className="flex items-center gap-1">
            <span>/</span>
            <button onClick={() => void load(crumbs.slice(0, i + 1).join("/"))} className="rounded px-1.5 py-0.5 hover:bg-raised hover:text-ink">{part}</button>
          </span>
        ))}
      </div>
      {error && <Err text={error} />}
      <div className="grid gap-4 md:grid-cols-2">
        <Card>
          {entries && entries.length === 0 && <p className="text-sm text-muted">Empty folder.</p>}
          {entries && entries.map((e) => (
            <button key={e.name} onClick={() => void open(e, path)} className="flex w-full items-center justify-between gap-2 rounded-md px-2 py-1.5 text-left text-sm hover:bg-raised">
              <span className="truncate">{e.is_dir ? "📁" : "📄"} {e.name}</span>
              <span className="shrink-0 text-xs text-muted">{formatEntrySize(e.size)}</span>
            </button>
          ))}
          {!entries && !error && <p className="text-sm text-muted">Loading…</p>}
        </Card>
        <Card>
          {fileError && <Err text={fileError} />}
          {!selected && !fileError && <p className="text-sm text-muted">Select a file to preview it here.</p>}
          {selected && (
            <>
              <p className="mb-2 truncate font-mono text-xs text-muted">{selected.path}</p>
              <pre className="max-h-[60vh] overflow-auto rounded-lg border border-line bg-[#070a12] p-3 text-xs"><code>{selected.content}</code></pre>
            </>
          )}
        </Card>
      </div>
    </Page>
  );
}

// ---------------------------------------------------------------------------
// Browser
// ---------------------------------------------------------------------------

export function BrowserPage() {
  const { data, error } = usePoll<BrowserSessions>(api.browserSessions, 3000);
  return (
    <Page title="Browser" description="Live state of Zayona's browser-automation tool — at most one page at a time, used by the agent for web tasks you've approved.">
      {error && <Err text={error} />}
      {data && !data.available && <Empty>{data.unavailable_reason ?? "Browser automation isn't available."}</Empty>}
      {data && data.available && data.sessions.length === 0 && <Empty>No active browser session. One will appear here when the agent opens a page.</Empty>}
      {data && data.available && data.sessions.map((s, i) => (
        <Card key={i}>
          <Row k="URL"><span className="break-all">{s.url}</span></Row>
          <Row k="Title">{s.title ?? "—"}</Row>
          <Row k="Status"><Pill tone={s.status === "active" ? "ok" : "neutral"}>{s.status}</Pill></Row>
          {s.approved_hosts.length > 0 && <Row k="Approved hosts">{s.approved_hosts.join(", ")}</Row>}
        </Card>
      ))}
    </Page>
  );
}
