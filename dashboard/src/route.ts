type SimplePage = "overview" | "models" | "status" | "settings" | "tools" | "projects" | "memory" | "skills" | "tasks" | "notifications" | "mcp" | "filesystem" | "browser";
const SIMPLE_PAGES: SimplePage[] = ["overview", "models", "status", "settings", "tools", "projects", "memory", "skills", "tasks", "notifications", "mcp", "filesystem", "browser"];

export type Route = { page: "chat"; id: string | null } | { page: SimplePage };

export function parseRoute(hash: string): Route {
  const path = hash.replace(/^#\/?/, "").split("?")[0];
  const [first, second] = path.split("/");
  if (first === "c" && second) return { page: "chat", id: decodeURIComponent(second) };
  if (first === "chat") return { page: "chat", id: null };
  if ((SIMPLE_PAGES as string[]).includes(first)) return { page: first as SimplePage };
  return { page: "overview" };
}

export const chatHref = (id: string | null) => (id ? `#/c/${encodeURIComponent(id)}` : "#/chat");

export function titleFrom(text: string): string {
  const one = text.replace(/\s+/g, " ").trim();
  return one.length <= 60 ? one : one.slice(0, 57).trimEnd() + "...";
}

export function formatUptime(s: number): string {
  if (s < 90) return `${Math.round(s)} s`;
  const m = s / 60;
  return m < 90 ? `${m.toFixed(1)} min` : `${(m / 60).toFixed(1)} h`;
}

export function formatSize(bytes: number): string {
  return `${(bytes / 1e9).toFixed(1)} GB`;
}
