import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, streamChat, type ChatEvent, type Message, type ModelsInfo } from "./api";
import RunsPanel from "./RunsPanel";
import { chatHref, titleFrom } from "./route";
import Markdown from "./Markdown";

interface Activity { callId: string; name: string; args: Record<string, unknown>; state: "running" | "waiting" | "ok" | "error" | "denied"; output?: string }
interface TurnInfo { thinking: string; durationS: number; tokens?: number; tokensPerS?: number; stopped?: string | null; steps?: number }
type Approval = Extract<ChatEvent, { type: "approval_required" }>;

interface Props { routeId: string | null; models: ModelsInfo | null; onChanged: () => void }

export default function ChatView({ routeId, models, onChanged }: Props) {
  const [convId, setConvId] = useState<string | null>(routeId);
  const [messages, setMessages] = useState<Message[]>([]);
  const [title, setTitle] = useState("New conversation");
  const [model, setModel] = useState<string>("");
  const [think, setThink] = useState(false);
  const [tools, setTools] = useState(() => { try { return localStorage.getItem("zayona.tools") === "1"; } catch { return false; } });
  const [activity, setActivity] = useState<Activity[]>([]);
  const [approval, setApproval] = useState<Approval | null>(null);
  const [showRuns, setShowRuns] = useState(false);
  const [runsTick, setRunsTick] = useState(0);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [live, setLive] = useState<{ answer: string; thinking: string } | null>(null);
  const [lastTurn, setLastTurn] = useState<TurnInfo | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const abort = useRef<AbortController | null>(null);
  const cancelRequested = useRef(false);
  const bottom = useRef<HTMLDivElement>(null);
  const box = useRef<HTMLTextAreaElement>(null);

  const load = useCallback(async (id: string) => {
    setLoading(true); setError(null);
    try {
      const c = await api.conversation(id);
      setMessages(c.messages); setTitle(c.title); setModel(c.model ?? "");
    } catch (e) { setError(e instanceof ApiError ? e.message : "Could not load the conversation."); }
    finally { setLoading(false); }
  }, []);

  // React to navigation (sidebar clicks, New chat) but never while our own reply is streaming.
  useEffect(() => {
    if (busy || routeId === convId) return;
    setConvId(routeId); setNotice(null); setError(null);
    if (routeId) void load(routeId);
    else { setMessages([]); setTitle("New conversation"); setModel(""); }
    box.current?.focus();
  }, [routeId]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { if (routeId) void load(routeId); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { bottom.current?.scrollIntoView({ block: "end" }); }, [messages, live]);
  useEffect(() => { box.current?.focus(); }, []);

  const send = async () => {
    const text = input.trim();
    if (!text || busy) return;
    setInput(""); setError(null); setNotice(null); setBusy(true); setActivity([]); setApproval(null); setLastTurn(null); cancelRequested.current = false;
    let capturedThinking = "";
    let capturedStats: { tokens?: number; tokens_per_s?: number; duration_s?: number } | undefined;
    let capturedStopped: string | null | undefined;
    let capturedSteps: number | undefined;
    const turnStarted = performance.now();
    let id = convId;
    try {
      if (!id) {
        const c = await api.create(titleFrom(text), model || null);
        id = c.id; setConvId(id); setTitle(c.title);
        history.replaceState(null, "", chatHref(id));
        onChanged();
      }
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Could not start the conversation.");
      setBusy(false); setInput(text); return;
    }
    setMessages((m) => [...m, { role: "user", content: text }]);
    setLive({ answer: "", thinking: "" });
    const ctl = new AbortController();
    abort.current = ctl;
    try {
      await streamChat(id, { content: text, model: model || null, think: think ? true : null }, (ev) => {
        if (ev.type === "tool_call") setActivity((a) => [...a, { callId: ev.call_id, name: ev.name, args: ev.arguments, state: ev.needs_approval ? "waiting" : "running" }]);
        else if (ev.type === "approval_required") setApproval(ev);
        else if (ev.type === "approval_result") { setApproval(null); setActivity((a) => a.map((x) => x.callId === ev.call_id ? { ...x, state: ev.approved ? "running" : "denied" } : x)); }
        else if (ev.type === "tool_result") setActivity((a) => a.map((x) => x.callId === ev.call_id ? { ...x, state: ev.ok ? "ok" : ev.status === "denied" ? "denied" : "error", output: ev.output } : x));
        else if (ev.type === "done" && ev.stopped === "max_steps") setNotice("The agent reached its step limit.");
        if (ev.type === "token") setLive((l) => l && { ...l, answer: l.answer + ev.content });
        else if (ev.type === "thinking") { capturedThinking += ev.content; setLive((l) => l && { ...l, thinking: l.thinking + ev.content }); }
        else if (ev.type === "done") { capturedStats = ev.stats; capturedStopped = ev.stopped; capturedSteps = ev.steps; }
        else if (ev.type === "start" && ev.dropped_messages) setNotice(`${ev.dropped_messages} older message(s) left out to fit the context window.`);
        else if (ev.type === "error") setError(ev.message + (ev.partial_saved ? " (the part generated so far was saved)" : ""));
      }, ctl.signal, tools);
    } catch (e) {
      if (!(e instanceof DOMException && e.name === "AbortError")) setError(e instanceof ApiError ? e.message : "The reply failed.");
    } finally {
      abort.current = null;
      setLastTurn({ thinking: capturedThinking, durationS: capturedStats?.duration_s ?? Math.round((performance.now() - turnStarted) / 10) / 100, tokens: capturedStats?.tokens, tokensPerS: capturedStats?.tokens_per_s, stopped: capturedStopped ?? (cancelRequested.current ? "cancelled" : null), steps: capturedSteps });
      setLive(null); setApproval(null); setRunsTick((n) => n + 1);
      await load(id);   // show exactly what the server saved (including partial replies)
      setBusy(false); onChanged(); box.current?.focus();
    }
  };

  const stop = () => {
    if (!abort.current || !convId) return;
    cancelRequested.current = true;
    void api.cancel(convId).catch(() => {});
    abort.current.abort();
  };

  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void send(); }
    else if (e.key === "Escape" && busy) stop();
  };

  const answer = async (approve: boolean) => {
    if (!approval) return;
    const id = approval.approval_id;
    setApproval(null);
    try { await api.decide(id, approve); } catch (e) { setError(e instanceof ApiError ? e.message : "Could not send your decision."); }
  };

  const toggleTools = (on: boolean) => { setTools(on); try { localStorage.setItem("zayona.tools", on ? "1" : "0"); } catch { /* optional */ } };

  const changeModel = async (name: string) => {
    setModel(name);
    if (convId) { try { await api.update(convId, { model: name }); } catch (e) { setError(e instanceof ApiError ? e.message : "Could not change the model."); } }
  };

  const empty = messages.length === 0 && !live;
  return (
    <div className="flex h-full flex-col" onKeyDown={(e) => e.key === "Escape" && busy && stop()}>
      <header className="glass flex flex-wrap items-center gap-3 rounded-none border-x-0 border-t-0 px-4 py-2.5 pl-14 md:pl-4">
        <h1 className="min-w-0 flex-1 truncate text-sm font-medium">{title}</h1>
        <label className="flex items-center gap-2 text-xs text-muted">
          Model
          <select value={model} onChange={(e) => void changeModel(e.target.value)} disabled={busy}
            className="rounded-md border border-line bg-raised px-2 py-1 text-ink focus:border-accent focus:outline-none">
            <option value="">{models ? `${models.default_model} (default)` : "default"}</option>
            {models?.models.filter((m) => m.name !== models.default_model).map((m) => <option key={m.name} value={m.name}>{m.name}</option>)}
          </select>
        </label>
        <label className="flex items-center gap-1.5 text-xs text-muted" title="Show the model's reasoning stream, if it has one">
          <input type="checkbox" checked={think} onChange={(e) => setThink(e.target.checked)} disabled={busy} className="accent-cyan-400" />
          Think
        </label>
        <label className="flex items-center gap-1.5 text-xs text-muted" title="Let the model use tools. Anything that changes files asks you first.">
          <input type="checkbox" checked={tools} onChange={(e) => toggleTools(e.target.checked)} disabled={busy} className="accent-cyan-400" />
          Tools
        </label>
        {convId && <button onClick={() => setShowRuns(!showRuns)} className="rounded-md border border-line px-2 py-1 text-xs text-muted transition-colors hover:border-accent/50 hover:text-ink">History</button>}
      </header>

      {showRuns && convId && <RunsPanel conversationId={convId} tick={runsTick} />}
      <div className="flex-1 overflow-y-auto" aria-live="polite">
        <div className="mx-auto w-full max-w-3xl space-y-5 px-4 py-6">
          {loading && <p className="flex items-center gap-2 text-sm text-muted"><span className="inline-block h-3.5 w-3.5 animate-spin rounded-full border-2 border-line border-t-accent" aria-hidden />Loading...</p>}
          {empty && !loading && !error && (
            <div className="animate-in pt-20 text-center">
              <div className="text-3xl font-semibold tracking-tight">
                <span className="bg-gradient-to-r from-accent to-accent2 bg-clip-text text-transparent">Zayona</span>
              </div>
              <p className="mt-2 text-sm text-muted">Local model, local data. Ask anything.</p>
            </div>
          )}
          {messages.map((m, i) => <Bubble key={i} role={m.role} text={m.content} />)}
          {lastTurn && <TurnSummary info={lastTurn} />}
          {activity.length > 0 && <ActivityList items={activity} />}
          {approval && <ApprovalCard a={approval} onAnswer={(v) => void answer(v)} />}
          {live && <Bubble role="assistant" text={live.answer} thinking={live.thinking} pending />}
          {notice && <p className="text-xs text-muted">{notice}</p>}
          {error && <p role="alert" className="rounded-xl border border-red-500/40 bg-red-500/10 px-3 py-2 text-sm text-red-300">{error}</p>}
          <div ref={bottom} />
        </div>
      </div>

      <div className="border-t border-line px-4 py-3">
        <div className="mx-auto flex max-w-3xl items-end gap-2">
          <textarea ref={box} value={input} onChange={(e) => setInput(e.target.value)} onKeyDown={onKey} rows={Math.min(8, Math.max(1, input.split("\n").length))}
            placeholder="Message Zayona...  (Enter to send, Shift+Enter for a new line)" aria-label="Message"
            className="glass min-h-[2.75rem] flex-1 resize-none px-3.5 py-2.5 text-sm placeholder:text-muted focus:border-accent/50 focus:outline-none" />
          {busy
            ? <button onClick={stop} className="h-11 rounded-xl border border-red-400/50 px-4 text-sm text-red-300 transition-colors hover:bg-red-500/10" title="Stop (Esc)">Stop</button>
            : <button onClick={() => void send()} disabled={!input.trim()} className="glow-accent h-11 rounded-xl bg-accent px-4 text-sm font-medium text-bg transition-opacity disabled:opacity-40">Send</button>}
        </div>
      </div>
    </div>
  );
}

function Bubble({ role, text, thinking, pending }: { role: string; text: string; thinking?: string; pending?: boolean }) {
  if (role === "user") {
    return <div className="animate-in ml-auto w-fit max-w-[85%] whitespace-pre-wrap break-words rounded-2xl rounded-br-sm bg-raised px-4 py-2.5 text-sm shadow-sm">{text}</div>;
  }
  return (
    <div className="animate-in max-w-full text-sm">
      {thinking && <details open className="mb-2 rounded-xl border border-line bg-panel/60 px-3 py-2 text-xs italic text-muted"><summary className="cursor-pointer not-italic">Thinking</summary><div className="mt-1 whitespace-pre-wrap">{thinking}</div></details>}
      {text ? <Markdown text={text} /> : pending && !thinking ? <span className="text-muted">Thinking<span className="animate-pulse">...</span></span> : null}
      {pending && text && <span className="ml-0.5 inline-block h-4 w-1.5 animate-pulse bg-accent align-middle" />}
    </div>
  );
}

function TurnSummary({ info }: { info: TurnInfo }) {
  const details = [
    info.tokens ? `${info.tokens.toLocaleString()} tokens` : null,
    info.tokensPerS ? `${info.tokensPerS.toFixed(1)} tok/s` : null,
    `${info.durationS.toFixed(2)}s`,
    info.steps ? `${info.steps} steps` : null,
    info.stopped ? `stopped: ${info.stopped}` : "completed",
  ].filter(Boolean).join(" · ");
  return <div className="rounded-lg border border-line/70 bg-panel/40 px-3 py-2 text-[11px] text-muted">
    {info.thinking && <details className="mb-1"><summary className="cursor-pointer text-accent">Model thinking</summary><div className="mt-1 whitespace-pre-wrap">{info.thinking}</div></details>}
    <span>{details}</span>
  </div>;
}

const STATE_STYLE: Record<Activity["state"], string> = {
  running: "text-accent", waiting: "text-amber-300", ok: "text-emerald-400", error: "text-red-300", denied: "text-red-300",
};

function ActivityList({ items }: { items: Activity[] }) {
  return (
    <ul className="animate-in space-y-1.5 text-xs">
      {items.map((a) => (
        <li key={a.callId} className="glass px-3 py-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className={`font-mono ${STATE_STYLE[a.state]}`}>{a.name}</span>
            <span className="truncate font-mono text-muted">{JSON.stringify(a.args).slice(0, 120)}</span>
            <span className={`ml-auto ${STATE_STYLE[a.state]}`}>{a.state === "waiting" ? "needs approval" : a.state}</span>
          </div>
          {a.output && <pre className="mt-1.5 max-h-40 overflow-auto whitespace-pre-wrap break-words text-muted">{a.output}</pre>}
        </li>
      ))}
    </ul>
  );
}

function ApprovalCard({ a, onAnswer }: { a: Approval; onAnswer: (approve: boolean) => void }) {
  const ref = useRef<HTMLButtonElement>(null);
  useEffect(() => { ref.current?.focus(); }, []);
  return (
    <div role="alertdialog" aria-label="Approval needed" className="animate-in rounded-xl border border-amber-400/50 bg-amber-400/10 p-4 text-sm shadow-[0_0_24px_-6px_rgba(251,191,36,0.3)]">
      <p className="font-medium text-amber-200">The agent wants to: {a.summary}</p>
      <p className="mt-1 text-xs text-muted">Permission: {a.category} · it is denied automatically after {a.timeout_s} s</p>
      {a.preview
        ? <pre className="mt-2 max-h-64 overflow-auto rounded-md bg-bg p-2 text-xs">{a.preview.split("\n").map((l, i) => <div key={i} className={l.startsWith("+") ? "text-emerald-300" : l.startsWith("-") ? "text-red-300" : "text-muted"}>{l || " "}</div>)}</pre>
        : <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-md bg-bg p-2 text-xs">{JSON.stringify(a.arguments, null, 2)}</pre>}
      <div className="mt-3 flex gap-2">
        <button ref={ref} onClick={() => onAnswer(true)} className="glow-accent rounded-lg bg-accent px-3 py-1.5 text-sm font-medium text-bg">Approve</button>
        <button onClick={() => onAnswer(false)} className="rounded-lg border border-line px-3 py-1.5 text-sm transition-colors hover:bg-raised">Deny</button>
      </div>
    </div>
  );
}
