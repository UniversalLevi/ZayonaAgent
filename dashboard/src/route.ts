export type Route = { page: "chat"; id: string | null } | { page: "models" | "status" | "settings" | "tools" | "projects" | "memory" | "skills" | "tasks" | "notifications" | "mcp" };

export function parseRoute(hash: string): Route {
  const path = hash.replace(/^#\/?/, "").split("?")[0];
  const [first, second] = path.split("/");
  if (first === "c" && second) return { page: "chat", id: decodeURIComponent(second) };
  if (first === "models" || first === "status" || first === "settings" || first === "tools" || first === "projects" || first === "memory" || first === "skills" || first === "tasks" || first === "notifications" || first === "mcp") return { page: first };
  return { page: "chat", id: null };
}

export const chatHref = (id: string | null) => (id ? `#/c/${encodeURIComponent(id)}` : "#/");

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
