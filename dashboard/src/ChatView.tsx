import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, streamChat, type Message, type ModelsInfo } from "./api";
import { chatHref, titleFrom } from "./route";
import Markdown from "./Markdown";

interface Props { routeId: string | null; models: ModelsInfo | null; onChanged: () => void }

export default function ChatView({ routeId, models, onChanged }: Props) {
  const [convId, setConvId] = useState<string | null>(routeId);
  const [messages, setMessages] = useState<Message[]>([]);
  const [title, setTitle] = useState("New conversation");
  const [model, setModel] = useState<string>("");
  const [think, setThink] = useState(false);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [live, setLive] = useState<{ answer: string; thinking: string } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const abort = useRef<AbortController | null>(null);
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
    setInput(""); setError(null); setNotice(null); setBusy(true);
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
        if (ev.type === "token") setLive((l) => l && { ...l, answer: l.answer + ev.content });
        else if (ev.type === "thinking") setLive((l) => l && { ...l, thinking: l.thinking + ev.content });
        else if (ev.type === "start" && ev.dropped_messages) setNotice(`${ev.dropped_messages} older message(s) left out to fit the context window.`);
        else if (ev.type === "error") setError(ev.message + (ev.partial_saved ? " (the part generated so far was saved)" : ""));
      }, ctl.signal);
    } catch (e) {
      if (!(e instanceof DOMException && e.name === "AbortError")) setError(e instanceof ApiError ? e.message : "The reply failed.");
    } finally {
      abort.current = null;
      setLive(null);
      await load(id);   // show exactly what the server saved (including partial replies)
      setBusy(false); onChanged(); box.current?.focus();
    }
  };

  const stop = () => {
    if (!abort.current || !convId) return;
    void api.cancel(convId).catch(() => {});
    abort.current.abort();
  };

  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void send(); }
    else if (e.key === "Escape" && busy) stop();
  };

  const changeModel = async (name: string) => {
    setModel(name);
    if (convId) { try { await api.update(convId, { model: name }); } catch (e) { setError(e instanceof ApiError ? e.message : "Could not change the model."); } }
  };

  const empty = messages.length === 0 && !live;
  return (
    <div className="flex h-full flex-col" onKeyDown={(e) => e.key === "Escape" && busy && stop()}>
      <header className="flex flex-wrap items-center gap-3 border-b border-line px-4 py-2.5 pl-14 md:pl-4">
        <h1 className="min-w-0 flex-1 truncate text-sm font-medium">{title}</h1>
        <label className="flex items-center gap-2 text-xs text-muted">
          Model
          <select value={model} onChange={(e) => void changeModel(e.target.value)} disabled={busy}
            className="rounded-md border border-line bg-raised px-2 py-1 text-ink">
            <option value="">{models ? `${models.default_model} (default)` : "default"}</option>
            {models?.models.filter((m) => m.name !== models.default_model).map((m) => <option key={m.name} value={m.name}>{m.name}</option>)}
          </select>
        </label>
        <label className="flex items-center gap-1.5 text-xs text-muted" title="Show the model's reasoning stream, if it has one">
          <input type="checkbox" checked={think} onChange={(e) => setThink(e.target.checked)} disabled={busy} className="accent-cyan-400" />
          Think
        </label>
      </header>

      <div className="flex-1 overflow-y-auto" aria-live="polite">
        <div className="mx-auto w-full max-w-3xl space-y-5 px-4 py-6">
          {loading && <p className="text-sm text-muted">Loading...</p>}
          {empty && !loading && !error && (
            <div className="pt-24 text-center">
              <div className="text-2xl font-semibold tracking-tight"><span className="text-accent">Zayona</span></div>
              <p className="mt-2 text-sm text-muted">Local model, local data. Ask anything.</p>
            </div>
          )}
          {messages.map((m, i) => <Bubble key={i} role={m.role} text={m.content} />)}
          {live && <Bubble role="assistant" text={live.answer} thinking={live.thinking} pending />}
          {notice && <p className="text-xs text-muted">{notice}</p>}
          {error && <p role="alert" className="rounded-md border border-red-500/40 bg-red-500/10 px-3 py-2 text-sm text-red-300">{error}</p>}
          <div ref={bottom} />
        </div>
      </div>

      <div className="border-t border-line px-4 py-3">
        <div className="mx-auto flex max-w-3xl items-end gap-2">
          <textarea ref={box} value={input} onChange={(e) => setInput(e.target.value)} onKeyDown={onKey} rows={Math.min(8, Math.max(1, input.split("\n").length))}
            placeholder="Message Zayona...  (Enter to send, Shift+Enter for a new line)" aria-label="Message"
            className="min-h-[2.75rem] flex-1 resize-none rounded-xl border border-line bg-panel px-3.5 py-2.5 text-sm placeholder:text-muted" />
          {busy
            ? <button onClick={stop} className="h-11 rounded-xl border border-red-400/50 px-4 text-sm text-red-300 hover:bg-red-500/10" title="Stop (Esc)">Stop</button>
            : <button onClick={() => void send()} disabled={!input.trim()} className="h-11 rounded-xl bg-accent px-4 text-sm font-medium text-bg disabled:opacity-40">Send</button>}
        </div>
      </div>
    </div>
  );
}

function Bubble({ role, text, thinking, pending }: { role: string; text: string; thinking?: string; pending?: boolean }) {
  if (role === "user") {
    return <div className="ml-auto w-fit max-w-[85%] whitespace-pre-wrap break-words rounded-2xl rounded-br-sm bg-raised px-4 py-2.5 text-sm">{text}</div>;
  }
  return (
    <div className="max-w-full text-sm">
      {thinking && <details open className="mb-2 rounded-md border border-line px-3 py-2 text-xs italic text-muted"><summary className="cursor-pointer not-italic">Thinking</summary><div className="mt-1 whitespace-pre-wrap">{thinking}</div></details>}
      {text ? <Markdown text={text} /> : pending && !thinking ? <span className="text-muted">Thinking<span className="animate-pulse">...</span></span> : null}
      {pending && text && <span className="ml-0.5 inline-block h-4 w-1.5 animate-pulse bg-accent align-middle" />}
    </div>
  );
}
