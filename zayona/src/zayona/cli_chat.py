"""Interactive chat REPL. All intelligence and storage stay in the backend; this only renders."""

import json
import re
from collections.abc import Callable
from datetime import datetime

from rich.console import Console
from rich.table import Table

from .cli_client import CliError

HELP = """[bold]Commands[/bold]
  /help              show this help
  /new               start a new conversation (created when you send the first message)
  /list              recent conversations
  /switch <id>       continue another conversation (id prefix from /list)
  /history \\[n]       show the last n messages (default 10)
  /rename <title>    rename this conversation
  /delete            delete this conversation (asks first)
  /model \\[name]      show or change the model for this conversation
  /think on|off|default   turn the model's reasoning stream on or off
  /agent on|off      let the model use tools (file access, maths, time); actions ask first
  /tools             list the tools the agent can use
  /unload            free the model from GPU memory
  /exit              leave (also Ctrl+D)
[dim]Ctrl+C while a reply is streaming stops it; the text so far is kept.[/dim]"""


def title_from(text: str) -> str:
    one_line = re.sub(r"\s+", " ", text).strip()
    return one_line if len(one_line) <= 60 else one_line[:57].rstrip() + "..."


def local_time(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return iso


def print_tools(console: Console, tools: list[dict]) -> None:
    table = Table(show_header=True, header_style="bold")
    for col in ("Tool", "Permission", "Asks first", "What it does"):
        table.add_column(col)
    for t in tools:
        table.add_row(t["name"], t["category"], "yes" if t["requires_approval"] else "no", t["description"])
    console.print(table)


class ChatSession:
    def __init__(
        self,
        api,
        console: Console,
        *,
        conversation_id: str | None = None,
        model: str | None = None,
        think: bool | None = None,
        read_line: Callable[[], str] | None = None,
        confirm: Callable[[str], bool] | None = None,
        agent: bool = False,
    ):
        self.api = api
        self.console = console
        self.conversation_id = conversation_id
        self.model = model
        self.think = think
        self._read_line = read_line
        self._confirm = confirm or (lambda _msg: False)
        self.agent = agent

    # -- rendering -------------------------------------------------------------------------

    def _say(self, text: str, style: str | None = None, end: str = "\n") -> None:
        self.console.print(text, style=style, end=end, markup=False, highlight=False, soft_wrap=True)

    def _error(self, message: str) -> None:
        self.console.print(f"[bold red]Error:[/bold red] {message}", highlight=False, soft_wrap=True)

    def show_messages(self, messages: list[dict]) -> None:
        for m in messages:
            label, style = ("you>", "cyan") if m["role"] == "user" else ("zayona>", "magenta")
            self.console.print(f"[bold {style}]{label}[/] ", end="")
            self._say(m["content"])
        if messages:
            self.console.print()

    # -- sending ----------------------------------------------------------------------------

    def send(self, text: str) -> bool:
        """Stream one reply. Returns False if the reply failed."""
        if self.conversation_id is None:
            conv = self.api.create_conversation(title=title_from(text), model=self.model)
            self.conversation_id = conv["id"]
        body: dict = {"content": text}
        if self.model:
            body["model"] = self.model
        if self.think is not None:
            body["think"] = self.think
        ok = True
        in_thinking = False
        stream = self.api.chat_stream(self.conversation_id, body, agent=self.agent)
        try:
            for ev in stream:
                kind = ev.get("type")
                if kind == "start":
                    if ev.get("dropped_messages"):
                        self._say(f"(note: {ev['dropped_messages']} older message(s) left out to fit the context window)", "dim")
                    self.console.print("[bold magenta]zayona>[/] ", end="")
                elif kind == "thinking":
                    if not in_thinking:
                        self._say("[thinking] ", "dim", end="")
                        in_thinking = True
                    self._say(ev["content"], "dim italic", end="")
                elif kind == "token":
                    if in_thinking:
                        self._say("")
                        self._say("[answer] ", "dim", end="")
                        in_thinking = False
                    self._say(ev["content"], end="")
                elif kind == "tool_call":
                    self._say("")
                    self._say(f"[tool] {ev['name']} {json.dumps(ev['arguments'], ensure_ascii=False)}", "cyan")
                elif kind == "approval_required":
                    self._say(f"[approval needed: {ev['category']}] {ev['summary']}", "bold yellow")
                    if ev.get("preview"):
                        for line in ev["preview"].splitlines()[:60]:
                            style = "green" if line.startswith("+") else "red" if line.startswith("-") else "dim"
                            self._say("    " + line, style)
                    else:
                        for k, v in ev["arguments"].items():
                            self._say(f"    {k}: {str(v)[:300]}", "yellow")
                    approved = self._confirm(f"Allow this action? (auto-denies in {ev['timeout_s']:g}s)")
                    self.api.decide(ev["approval_id"], approved)
                elif kind == "tool_result":
                    shown = ev["output"] if len(ev["output"]) <= 1200 else ev["output"][:1200] + " ..."
                    self._say(f"[{'ok' if ev['ok'] else ev['status']}] {shown}", "green" if ev["ok"] else "red")
                    self.console.print("[bold magenta]zayona>[/] ", end="")
                elif kind == "done":
                    self._say("")
                    if ev.get("stopped") == "max_steps":
                        self._say("(step limit reached)", "yellow")
                    if ev.get("stopped") == "cancelled":
                        self._say("(stopped; the text so far was saved)", "yellow")
                    stats = ev.get("stats") or {}
                    if stats.get("tokens"):
                        bits = [f"{stats['tokens']} tokens"]
                        if stats.get("tokens_per_s"):
                            bits.append(f"{stats['tokens_per_s']} tok/s")
                        bits.append(f"{stats['duration_s']}s")
                        self._say(" | ".join(bits), "dim")
                elif kind == "error":
                    ok = False
                    self._say("")
                    self._error(ev.get("message", "The reply failed."))
                    if ev.get("partial_saved"):
                        self._say("(the part generated so far was saved)", "dim")
        except KeyboardInterrupt:
            ok = False
            try:
                self.api.cancel(self.conversation_id)
            except CliError:
                pass  # closing the stream below also cancels the reply
            self._say("\n(stopped)", "yellow")
        finally:
            close = getattr(stream, "close", None)
            if close:
                close()  # drops the connection, which cancels generation on the backend
        self.console.print()
        return ok

    # -- slash commands ------------------------------------------------------------------------

    def handle_command(self, line: str) -> bool:
        """Return True to leave the chat."""
        cmd, _, arg = line[1:].partition(" ")
        cmd, arg = cmd.lower(), arg.strip()
        try:
            if cmd in {"exit", "quit", "q"}:
                return True
            if cmd == "help":
                self.console.print(HELP)
            elif cmd == "new":
                self.conversation_id = None
                self._say("Started a new conversation. It is saved when you send your first message.", "dim")
            elif cmd == "list":
                self.print_conversations(self.api.conversations(limit=10))
            elif cmd == "switch":
                self._switch(arg)
            elif cmd == "history":
                self._history(arg)
            elif cmd == "rename":
                self._rename(arg)
            elif cmd == "delete":
                self._delete()
            elif cmd == "model":
                self._model(arg)
            elif cmd == "think":
                self._think(arg)
            elif cmd == "agent":
                if arg.lower() not in {"on", "off"}:
                    raise CliError("Usage: /agent on|off")
                self.agent = arg.lower() == "on"
                self._say(f"Agent mode: {arg.lower()}.", "dim")
            elif cmd == "tools":
                print_tools(self.console, self.api.tools())
            elif cmd == "unload":
                res = self.api.unload(self.model)
                self._say(f"Unloaded {res['unloaded']} from memory.", "dim")
            else:
                self._say(f"Unknown command /{cmd}. Type /help.", "yellow")
        except CliError as e:
            self._error(str(e))
        return False

    def print_conversations(self, convs: list[dict]) -> None:
        if not convs:
            self._say("No conversations yet.", "dim")
            return
        table = Table(show_header=True, header_style="bold")
        for col in ("ID", "Title", "Model", "Msgs", "Updated"):
            table.add_column(col)
        for c in convs:
            mark = "*" if c["id"] == self.conversation_id else ""
            table.add_row(c["id"][:8] + mark, c["title"], c["model"] or "-", str(c["message_count"]), local_time(c["updated_at"]))
        self.console.print(table)

    def _require_conversation(self) -> str:
        if self.conversation_id is None:
            raise CliError("No active conversation yet. Send a message first.")
        return self.conversation_id

    def _switch(self, ref: str) -> None:
        if not ref:
            raise CliError("Usage: /switch <id prefix>. See /list.")
        from .cli import resolve_conversation  # local import avoids a cycle

        self.conversation_id = resolve_conversation(self.api, ref)
        conv = self.api.conversation(self.conversation_id)
        self.model = conv["model"] or self.model
        self._say(f"Switched to: {conv['title']}", "dim")
        self.show_messages(conv["messages"][-4:])

    def _history(self, arg: str) -> None:
        cid = self._require_conversation()
        n = int(arg) if arg.isdigit() and int(arg) > 0 else 10
        self.show_messages(self.api.conversation(cid)["messages"][-n:])

    def _rename(self, title: str) -> None:
        cid = self._require_conversation()
        if not title:
            raise CliError("Usage: /rename <new title>")
        self.api.update_conversation(cid, title=title)
        self._say("Renamed.", "dim")

    def _delete(self) -> None:
        cid = self._require_conversation()
        if not self._confirm("Delete this conversation and all its messages?"):
            self._say("Not deleted.", "dim")
            return
        self.api.delete_conversation(cid)
        self.conversation_id = None
        self._say("Deleted.", "dim")

    def _model(self, name: str) -> None:
        info = self.api.models()
        if not name:
            self._say(f"Model: {self.model or info['default_model']} (default: {info['default_model']})", "dim")
            self._say("Installed: " + ", ".join(m["name"] for m in info["models"]), "dim")
            return
        installed = [m["name"] for m in info["models"]]
        if name not in installed:
            raise CliError(f"'{name}' is not installed. Installed: {', '.join(installed) or 'none'}.")
        self.model = name
        if self.conversation_id:
            self.api.update_conversation(self.conversation_id, model=name)
        self._say(f"Model set to {name}.", "dim")

    def _think(self, arg: str) -> None:
        choices = {"on": True, "off": False, "default": None}
        if arg.lower() not in choices:
            raise CliError("Usage: /think on|off|default")
        self.think = choices[arg.lower()]
        self._say(f"Reasoning stream: {arg.lower()}.", "dim")

    # -- main loop -------------------------------------------------------------------------

    def repl(self) -> None:
        assert self._read_line is not None, "repl() needs a read_line function"
        self._say("Type a message, or /help for commands. Ctrl+D or /exit to leave.", "dim")
        while True:
            try:
                line = self._read_line().strip()
            except EOFError:
                break
            except KeyboardInterrupt:
                self._say("(use /exit or Ctrl+D to leave)", "dim")
                continue
            if not line:
                continue
            if line.startswith("/"):
                if self.handle_command(line):
                    break
                continue
            try:
                self.send(line)
            except CliError as e:
                self._error(str(e))
