export interface Conversation { id: string; title: string; model: string | null; message_count: number; updated_at: string }
export interface Message { role: "user" | "assistant"; content: string; created_at?: string }
export interface ConversationDetail extends Conversation { messages: Message[] }
export interface ModelsInfo { default_model: string; models: { name: string; size_bytes: number }[] }
export interface Health {
  status: string; version: string; uptime_s: number; database: { ok: boolean };
  ollama: { available: boolean; error?: string | null; models: string[]; default_model: string; default_model_installed: boolean };
}
export type ChatEvent =
  | { type: "start"; dropped_messages?: number }
  | { type: "token"; content: string }
  | { type: "thinking"; content: string }
  | { type: "tool_call"; call_id: string; name: string; arguments: Record<string, unknown>; needs_approval: boolean; category: string | null }
  | { type: "approval_required"; approval_id: string; call_id: string; name: string; arguments: Record<string, unknown>; category: string; summary: string; preview?: string | null; timeout_s: number }
  | { type: "approval_result"; call_id: string; approved: boolean; outcome: string }
  | { type: "tool_result"; call_id: string; name: string; ok: boolean; status: string; output: string; duration_s: number }
  | { type: "done"; status?: string; run_id?: string; stopped?: string | null; steps?: number; stats?: { tokens?: number; tokens_per_s?: number; duration_s?: number } }
  | { type: "error"; message: string; partial_saved?: boolean };

export interface ToolInfo { name: string; description: string; category: string; requires_approval: boolean }
export interface RunSummary { id: string; request: string; status: string; error: string | null; model: string; started_at: string; step_count: number }
export interface RunStep { idx: number; kind: string; name: string | null; arguments: Record<string, unknown> | null; output: string | null; status: string; approval: string | null; duration_ms: number }
export interface RunDetail extends RunSummary { steps: RunStep[] }

export interface ProjectList { active: string; projects: { name: string; path: string; active: boolean; exists: boolean }[] }
export interface MemoryEntry { key: string; value: string; tags: string[]; created_at: string; updated_at: string; has_embedding?: boolean | null }

export interface Skill {
  id: string; name: string; description: string; prompt: string;
  system_prompt: string | null; tools: string[]; created_at: string; updated_at: string;
}
export interface ScheduledTask {
  id: string; name: string; prompt: string; schedule_type: "interval" | "daily" | "once";
  skill_id: string | null; model: string | null; interval_s: number | null; time_of_day: string | null;
  run_at: string | null; enabled: boolean; last_run_at: string | null; next_run_at: string | null;
  last_status: string | null; last_result: string | null; run_count: number;
  created_at: string; updated_at: string;
}
export interface Notification { id: number; kind: string; title: string; body: string; read: boolean; created_at: string }

export interface FileEntry { name: string; is_dir: boolean; size: number | null; modified_at: string }
export interface FileTree { path: string; entries: FileEntry[] }
export interface FileContent { path: string; content: string; size: number; modified_at: string }
export interface BrowserSession { url: string; title: string | null; status: "active" | "closed"; approved_hosts: string[] }
export interface BrowserSessions { available: boolean; unavailable_reason: string | null; sessions: BrowserSession[] }

export interface McpServer {
  id: string; name: string; command: string; args: string[]; env: Record<string, string>;
  enabled: boolean; status: "connecting" | "connected" | "error" | "disconnected";
  last_error: string | null; tool_count: number; created_at: string; updated_at: string;
}
export interface McpTool { name: string; description: string }

export interface DoctorCheck { status: "ok" | "warn" | "fail"; name: string; detail: string; hint: string }
export interface DoctorReport { worst: "ok" | "warn" | "fail"; checks: DoctorCheck[] }
export interface Backup { name: string; size_bytes: number; created_at: string }
export interface AutostartInfo { supported: boolean; status: "enabled" | "disabled" | null; message: string | null }

export class ApiError extends Error {}

async function detail(resp: Response): Promise<string> {
  try {
    const d = (await resp.json()).detail;
    if (Array.isArray(d)) return `Invalid input: ${d[0]?.msg ?? "rejected"}`;
    if (d) return String(d);
  } catch { /* not JSON */ }
  return `Backend returned HTTP ${resp.status}`;
}

export async function request<T>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  let resp: Response;
  try {
    resp = await fetch(path, {
      method, signal,
      headers: body === undefined ? undefined : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (e) {
    if (e instanceof DOMException && e.name === "AbortError") throw e;
    throw new ApiError("Cannot reach the Zayona backend. Is it running? (zayona start)");
  }
  if (!resp.ok) throw new ApiError(await detail(resp));
  return resp.status === 204 ? (undefined as T) : ((await resp.json()) as T);
}

export const api = {
  health: () => request<Health>("GET", "/health"),
  config: () => request<Record<string, unknown>>("GET", "/config"),
  models: () => request<ModelsInfo>("GET", "/models"),
  loadModel: (model?: string) => request<{ loaded: string }>("POST", "/models/load", { model: model ?? null }),
  unloadModel: (model?: string) => request<{ unloaded: string }>("POST", "/models/unload", { model: model ?? null }),
  conversations: () => request<Conversation[]>("GET", "/conversations?limit=200"),
  conversation: (id: string) => request<ConversationDetail>("GET", `/conversations/${id}`),
  create: (title?: string, model?: string | null) =>
    request<Conversation>("POST", "/conversations", { ...(title ? { title } : {}), ...(model ? { model } : {}) }),
  update: (id: string, patch: { title?: string; model?: string }) => request<Conversation>("PATCH", `/conversations/${id}`, patch),
  remove: (id: string) => request<void>("DELETE", `/conversations/${id}`),
  projects: () => request<ProjectList>("GET", "/projects"),
  addProject: (path: string, name?: string) => request<ProjectList>("POST", "/projects", { path, name: name || null, use: true }),
  useProject: (name: string) => request<ProjectList>("POST", `/projects/${encodeURIComponent(name)}/use`),
  removeProject: (name: string) => request<ProjectList>("DELETE", `/projects/${encodeURIComponent(name)}`),
  tools: () => request<ToolInfo[]>("GET", "/tools"),
  decide: (approvalId: string, approve: boolean) => request<unknown>("POST", `/approvals/${approvalId}`, { approve }),
  runs: (id: string) => request<RunSummary[]>("GET", `/conversations/${id}/runs`),
  run: (runId: string) => request<RunDetail>("GET", `/runs/${runId}`),
  cancel: (id: string) => request<unknown>("POST", `/conversations/${id}/cancel`),
  memoryList: (q?: string) => request<MemoryEntry[]>("GET", `/memory${q ? `?q=${encodeURIComponent(q)}` : ""}`),
  memorySet: (key: string, value: string, tags: string[]) => request<MemoryEntry>("POST", "/memory", { key, value, tags }),
  memoryDelete: (key: string) => request<void>("DELETE", `/memory/${encodeURIComponent(key)}`),

  skills: () => request<Skill[]>("GET", "/skills"),
  createSkill: (body: { name: string; prompt: string; description?: string; system_prompt?: string | null; tools?: string[] }) =>
    request<Skill>("POST", "/skills", body),
  updateSkill: (id: string, patch: Partial<Pick<Skill, "name" | "prompt" | "description" | "system_prompt" | "tools">>) =>
    request<Skill>("PATCH", `/skills/${id}`, patch),
  deleteSkill: (id: string) => request<void>("DELETE", `/skills/${id}`),

  tasks: () => request<ScheduledTask[]>("GET", "/tasks"),
  createTask: (body: {
    name: string; prompt: string; schedule_type: "interval" | "daily" | "once";
    skill_id?: string | null; model?: string | null; interval_s?: number | null;
    time_of_day?: string | null; run_at?: string | null; enabled?: boolean;
  }) => request<ScheduledTask>("POST", "/tasks", body),
  updateTask: (id: string, patch: Partial<ScheduledTask>) => request<ScheduledTask>("PATCH", `/tasks/${id}`, patch),
  deleteTask: (id: string) => request<void>("DELETE", `/tasks/${id}`),

  notifications: (unreadOnly = false) =>
    request<Notification[]>("GET", `/notifications?unread_only=${unreadOnly}`),
  markNotificationRead: (id: number) => request<void>("POST", `/notifications/${id}/read`),
  markAllNotificationsRead: () => request<void>("POST", "/notifications/read-all"),

  mcpServers: () => request<McpServer[]>("GET", "/mcp/servers"),
  mcpServerTools: (id: string) => request<McpTool[]>("GET", `/mcp/servers/${id}/tools`),
  createMcpServer: (body: { name: string; command: string; args?: string[]; env?: Record<string, string>; enabled?: boolean }) =>
    request<McpServer>("POST", "/mcp/servers", body),
  updateMcpServer: (id: string, patch: Partial<Pick<McpServer, "name" | "command" | "args" | "env" | "enabled">>) =>
    request<McpServer>("PATCH", `/mcp/servers/${id}`, patch),
  reconnectMcpServer: (id: string) => request<McpServer>("POST", `/mcp/servers/${id}/reconnect`),
  deleteMcpServer: (id: string) => request<void>("DELETE", `/mcp/servers/${id}`),

  doctor: () => request<DoctorReport>("GET", "/system/doctor"),
  backups: () => request<Backup[]>("GET", "/system/backups"),
  createBackup: () => request<Backup>("POST", "/system/backups"),
  autostart: () => request<AutostartInfo>("GET", "/system/autostart"),
  autostartEnable: () => request<AutostartInfo>("POST", "/system/autostart/enable"),
  autostartDisable: () => request<AutostartInfo>("POST", "/system/autostart/disable"),

  fileTree: (path = "") => request<FileTree>("GET", `/filesystem/tree?path=${encodeURIComponent(path)}`),
  fileContent: (path: string) => request<FileContent>("GET", `/filesystem/file?path=${encodeURIComponent(path)}`),
  browserSessions: () => request<BrowserSessions>("GET", "/browser/sessions"),
};

/** Split an SSE buffer into complete events plus the unfinished remainder. */
export function parseSSE(buffer: string): { events: ChatEvent[]; rest: string } {
  const parts = buffer.replace(/\r\n/g, "\n").split("\n\n");
  const rest = parts.pop() ?? "";
  const events: ChatEvent[] = [];
  for (const part of parts) {
    for (const line of part.split("\n")) {
      if (!line.startsWith("data: ")) continue;
      try { events.push(JSON.parse(line.slice(6)) as ChatEvent); } catch { /* ignore malformed event */ }
    }
  }
  return { events, rest };
}

export async function streamChat(
  id: string, body: { content: string; model?: string | null; think?: boolean | null },
  onEvent: (e: ChatEvent) => void, signal: AbortSignal, agent = false,
): Promise<void> {
  let resp: Response;
  try {
    resp = await fetch(`/conversations/${id}/${agent ? "agent" : "chat"}`, {
      method: "POST", signal, headers: { "Content-Type": "application/json" },
      body: JSON.stringify(Object.fromEntries(Object.entries(body).filter(([, v]) => v != null))),
    });
  } catch (e) {
    if (e instanceof DOMException && e.name === "AbortError") throw e;
    throw new ApiError("Cannot reach the Zayona backend. Is it running? (zayona start)");
  }
  if (!resp.ok || !resp.body) throw new ApiError(await detail(resp));
  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    const { events, rest } = parseSSE(buf);
    buf = rest;
    events.forEach(onEvent);
  }
}
