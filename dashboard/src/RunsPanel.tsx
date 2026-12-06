import { useEffect, useState } from "react";
import { api, type RunDetail, type RunSummary } from "./api";

export default function RunsPanel({ conversationId, tick }: { conversationId: string; tick: number }) {
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [open, setOpen] = useState<RunDetail | null>(null);
  useEffect(() => { api.runs(conversationId).then(setRuns).catch(() => setRuns([])); setOpen(null); }, [conversationId, tick]);
  return (
    <div className="max-h-64 overflow-y-auto border-b border-line bg-panel px-4 py-3 text-xs">
      <div className="mx-auto max-w-3xl">
        {runs.length === 0 && <p className="text-muted">No agent tasks in this conversation yet. Turn on Tools and ask for something.</p>}
        {runs.map((r) => (
          <div key={r.id} className="border-b border-line py-1.5 last:border-0">
            <button className="flex w-full items-center gap-2 text-left" onClick={() => api.run(r.id).then((d) => setOpen(open?.id === r.id ? null : d))}>
              <span className={r.status === "completed" ? "text-emerald-400" : r.status === "running" ? "text-accent" : "text-red-300"}>{r.status}</span>
              <span className="min-w-0 flex-1 truncate">{r.request}</span>
              <span className="text-muted">{r.step_count} steps</span>
            </button>
            {open?.id === r.id && (
              <ol className="mt-2 space-y-1 pl-3">
                {open.error && <li className="text-red-300">{open.error}</li>}
                {open.steps.map((s) => (
                  <li key={s.idx}>
                    <span className="font-mono text-accent">{s.kind === "tool" ? s.name : "model"}</span>{" "}
                    <span className="text-muted">{s.status}{s.approval ? ` · ${s.approval}` : ""} · {s.duration_ms} ms</span>
                    {s.arguments && <div className="truncate font-mono text-muted">{JSON.stringify(s.arguments)}</div>}
                    {s.output && <div className="whitespace-pre-wrap break-words text-muted">{s.output.slice(0, 300)}</div>}
                  </li>
                ))}
              </ol>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}
