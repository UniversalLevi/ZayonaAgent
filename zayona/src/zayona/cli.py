"""The `zayona` command line interface."""

import functools
import sys
from pathlib import Path

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.table import Table

from . import __version__
from .cli_chat import ChatSession, local_time, print_tools
from .cli_client import ApiClient, CliError
from .config import Settings
from .doctor import FAIL, OK, WARN, run_checks
from .process import start_backend, stop_backend

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Zayona Agent: your local-first personal AI workstation.",
)
conv_app = typer.Typer(help="Manage saved conversations.", invoke_without_command=True)
app.add_typer(conv_app, name="conversations")

console = Console()
err_console = Console(stderr=True)


def load_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as e:
        problems = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())
        raise CliError(f"Invalid configuration: {problems}") from None


def cli_command(fn):
    """Turn CliError into one clean red line and exit code 1."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except CliError as e:
            err_console.print(f"[bold red]Error:[/bold red] {e}", highlight=False, soft_wrap=True)
            raise typer.Exit(1) from None

    return wrapper


def resolve_conversation(api, ref: str) -> str:
    matches = [c for c in api.conversations(limit=200) if c["id"].startswith(ref)]
    if not matches:
        raise CliError(f"No conversation id starts with '{ref}'. List them with: zayona conversations")
    if len(matches) > 1:
        raise CliError(f"'{ref}' matches {len(matches)} conversations; type more characters.")
    return matches[0]["id"]


def _table(*columns: str) -> Table:
    t = Table(show_header=True, header_style="bold")
    for c in columns:
        t.add_column(c)
    return t


@app.command()
@cli_command
def serve():
    """Run the backend in this window (Ctrl+C to stop)."""
    from .__main__ import main

    raise typer.Exit(main())


@app.command()
@cli_command
def start():
    """Start the backend in the background."""
    settings = load_settings()
    started, pid = start_backend(settings, ApiClient(settings))
    where = f"http://{settings.host}:{settings.port}"
    if started:
        console.print(f"Zayona backend started (PID {pid}) at {where}")
    else:
        console.print(f"Zayona backend is already running at {where}")


@app.command()
@cli_command
def dashboard(
    open_browser: bool = typer.Option(True, "--open/--no-open", help="Open the dashboard in your browser."),
):
    """Open the web dashboard (starts the backend if needed)."""
    import webbrowser

    settings = load_settings()
    if not (settings.dashboard_dir / "index.html").is_file():
        raise CliError(
            f"The dashboard has not been built yet ({settings.dashboard_dir}). "
            "Build it with: cd dashboard; npm install; npm run build"
        )
    api = ApiClient(settings)
    start_backend(settings, api)
    url = f"http://{settings.host}:{settings.port}/"
    console.print(f"Dashboard: {url}")
    if open_browser and not webbrowser.open(url):
        console.print("[yellow]Could not open a browser automatically; open the address above yourself.[/yellow]")


@app.command()
@cli_command
def stop():
    """Stop the background backend."""
    settings = load_settings()
    result = stop_backend(settings, ApiClient(settings))
    console.print(
        {"not running": "Zayona backend is not running.", "graceful": "Zayona backend stopped cleanly.",
         "forced": "Zayona backend did not exit in time and was force-stopped."}[result]
    )


@app.command()
@cli_command
def status():
    """Show backend, database and Ollama status."""
    settings = load_settings()
    api = ApiClient(settings)
    if not api.is_up():
        console.print(f"Backend: [red]not running[/red] (expected at http://{settings.host}:{settings.port})")
        console.print("Start it with: zayona start")
        raise typer.Exit(1)
    h = api.health()
    o = h["ollama"]
    mins = h["uptime_s"] / 60
    console.print(f"Backend:   [green]running[/green]  v{h['version']}  up {mins:.1f} min  ({h['status']})")
    console.print(f"Database:  {'[green]ok[/green]' if h['database']['ok'] else '[red]error[/red]'}")
    if o["available"]:
        installed = "[green]installed[/green]" if o["default_model_installed"] else "[red]NOT installed[/red]"
        console.print(f"Ollama:    [green]reachable[/green]  {len(o['models'])} model(s)")
        console.print(f"Model:     {o['default_model']} ({installed})")
    else:
        console.print(f"Ollama:    [red]unavailable[/red]  {o['error']}", highlight=False)
    raise typer.Exit(0 if h["status"] == "ok" else 1)


@app.command()
@cli_command
def models():
    """List installed models."""
    settings = load_settings()
    info = ApiClient(settings).models()
    table = _table("Model", "Size", "Default")
    for m in info["models"]:
        table.add_row(m["name"], f"{m['size_bytes'] / 1e9:.1f} GB", "yes" if m["name"] == info["default_model"] else "")
    console.print(table)


projects_app = typer.Typer(help="Choose which folder the agent works in.", invoke_without_command=True)
app.add_typer(projects_app, name="projects")


def _print_projects(info: dict) -> None:
    table = _table("", "Project", "Folder")
    for p in info["projects"]:
        table.add_row("*" if p["active"] else "", p["name"], p["path"] + ("" if p["exists"] else "  (missing)"))
    console.print(table)


@projects_app.callback()
@cli_command
def projects_list(ctx: typer.Context):
    """List projects (the active one is marked *)."""
    if ctx.invoked_subcommand is None:
        _print_projects(ApiClient(load_settings()).projects())


@projects_app.command("add")
@cli_command
def projects_add(
    path: str = typer.Argument(..., help="Folder of the project."),
    name: str | None = typer.Option(None, "--name", help="Short name (default: the folder name)."),
    use: bool = typer.Option(True, "--use/--no-use", help="Make it the active project."),
):
    """Add a project folder."""
    _print_projects(ApiClient(load_settings()).add_project(str(Path(path).expanduser().resolve()), name, use))


@projects_app.command("use")
@cli_command
def projects_use(name: str = typer.Argument(...)):
    """Make a project the active one."""
    _print_projects(ApiClient(load_settings()).use_project(name))


@projects_app.command("remove")
@cli_command
def projects_remove(name: str = typer.Argument(...)):
    """Forget a project (its folder is not touched)."""
    _print_projects(ApiClient(load_settings()).remove_project(name))


@app.command()
@cli_command
def tools():
    """List the tools the agent can use."""
    print_tools(console, ApiClient(load_settings()).tools())


@app.command()
@cli_command
def runs(ref: str = typer.Argument(..., help="Conversation id prefix, or a run id to show its steps.")):
    """Show agent task history for a conversation (or one run in detail)."""
    api = ApiClient(load_settings())
    convs = [c for c in api.conversations(limit=200) if c["id"].startswith(ref)]
    if not convs:  # not a conversation: treat it as a run id
        r = api.run(ref)
        console.print(f"[bold]{r['request']}[/bold]  [dim]{r['status']}  model: {r['model']}[/dim]", highlight=False)
        if r["error"]:
            console.print(f"[red]{r['error']}[/red]", highlight=False)
        for s in r["steps"]:
            label = f"tool {s['name']} {s['arguments']}" if s["kind"] == "tool" else "model"
            extra = f" approval={s['approval']}" if s["approval"] else ""
            console.print(f"{s['idx']:>2}. {label} -> {s['status']}{extra} ({s['duration_ms']} ms)", highlight=False)
            if s["output"]:
                console.print(f"    {s['output'][:300]}", style="dim", highlight=False)
        return
    table = _table("Run", "Status", "Steps", "Started", "Request")
    for r in api.runs(convs[0]["id"]):
        table.add_row(r["id"], r["status"], str(r["step_count"]), local_time(r["started_at"]), r["request"][:50])
    console.print(table)


@app.command()
@cli_command
def unload(model: str | None = typer.Argument(None, help="Model to unload (default: the default model).")):
    """Free a model from GPU memory now."""
    res = ApiClient(load_settings()).unload(model)
    console.print(f"Unloaded {res['unloaded']}.")


@app.command()
@cli_command
def chat(
    message: str | None = typer.Option(None, "--message", "-m", help="Send one message, print the reply and exit."),
    conversation: str | None = typer.Option(None, "--conversation", "-c", help="Continue this conversation (id prefix)."),
    last: bool = typer.Option(False, "--last", "-l", help="Continue the most recent conversation."),
    model: str | None = typer.Option(None, "--model", help="Model to use."),
    think: bool | None = typer.Option(None, "--think/--no-think", help="Show or hide the model's reasoning stream."),
    agent: bool = typer.Option(False, "--agent", "-a", help="Let the model use tools (actions ask for your approval)."),
):
    """Chat with your local model."""
    settings = load_settings()
    api = ApiClient(settings)
    if not api.is_up():
        console.print("[dim]Backend is not running; starting it...[/dim]")
        start_backend(settings, api)

    conversation_id = None
    if conversation:
        conversation_id = resolve_conversation(api, conversation)
    elif last:
        convs = api.conversations(limit=1)
        if not convs:
            raise CliError("There are no conversations yet. Run `zayona chat` to start one.")
        conversation_id = convs[0]["id"]

    session = ChatSession(
        api, console, conversation_id=conversation_id, model=model, think=think,
        confirm=lambda msg: typer.confirm(msg, default=False), agent=agent,
    )
    if message is not None:
        if conversation_id:
            session.model = model or api.conversation(conversation_id)["model"]
        if not session.send(message):
            raise typer.Exit(1)
        return

    if conversation_id:
        conv = api.conversation(conversation_id)
        session.model = model or conv["model"]
        console.print(f"[bold]Resuming:[/bold] {conv['title']}")
        session.show_messages(conv["messages"][-6:])
    try:
        info = api.models()
        shown = session.model or info["default_model"]
        console.print(f"[bold]Zayona chat[/bold]  model: {shown}")
    except CliError as e:
        console.print(f"[yellow]Warning:[/yellow] {e}", highlight=False)

    import threading

    def _warm_up() -> None:  # load the model while the user types their first message
        try:
            api.load(session.model)
        except CliError:
            pass  # a real error will be reported when they send a message

    threading.Thread(target=_warm_up, daemon=True).start()

    from prompt_toolkit import PromptSession
    from prompt_toolkit.history import FileHistory

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    prompt = PromptSession(history=FileHistory(str(settings.data_dir / "cli_history.txt")))
    session._read_line = lambda: prompt.prompt([("ansicyan bold", "you> ")])
    session.repl()


@conv_app.callback()
@cli_command
def conversations(ctx: typer.Context):
    """List saved conversations (or use a subcommand)."""
    if ctx.invoked_subcommand is not None:
        return
    convs = ApiClient(load_settings()).conversations(limit=50)
    if not convs:
        console.print("No conversations yet. Start one with: zayona chat")
        return
    table = _table("ID", "Title", "Model", "Msgs", "Updated")
    for c in convs:
        table.add_row(c["id"][:8], c["title"], c["model"] or "-", str(c["message_count"]), local_time(c["updated_at"]))
    console.print(table)


@conv_app.command("show")
@cli_command
def conversations_show(ref: str = typer.Argument(..., help="Conversation id prefix.")):
    """Print a whole conversation."""
    api = ApiClient(load_settings())
    conv = api.conversation(resolve_conversation(api, ref))
    console.print(f"[bold]{conv['title']}[/bold]  [dim]{conv['id']}  model: {conv['model'] or '-'}[/dim]\n", highlight=False)
    ChatSession(api, console).show_messages(conv["messages"])


@conv_app.command("rename")
@cli_command
def conversations_rename(ref: str = typer.Argument(...), title: str = typer.Argument(...)):
    """Rename a conversation."""
    api = ApiClient(load_settings())
    api.update_conversation(resolve_conversation(api, ref), title=title)
    console.print("Renamed.")


@conv_app.command("delete")
@cli_command
def conversations_delete(
    ref: str = typer.Argument(...), yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask first.")
):
    """Delete a conversation and its messages."""
    api = ApiClient(load_settings())
    cid = resolve_conversation(api, ref)
    if not yes and not typer.confirm(f"Delete conversation {cid[:8]} and all its messages?", default=False):
        console.print("Not deleted.")
        raise typer.Exit(1)
    api.delete_conversation(cid)
    console.print("Deleted.")


@app.command("config")
@cli_command
def config_cmd():
    """Show the effective configuration (environment variables and .env)."""
    settings = load_settings()
    table = _table("Setting", "Value")
    for name, value in settings.model_dump().items():
        table.add_row(f"ZAYONA_{name.upper()}", str(value))
    console.print(table)
    console.print("[dim]Change a value with an environment variable or a .env file in the project folder.[/dim]")


@app.command()
@cli_command
def doctor():
    """Check that everything needed to run Zayona is working."""
    settings = load_settings()
    api = ApiClient(settings)
    tag = {OK: "[green] OK [/green]", WARN: "[yellow]WARN[/yellow]", FAIL: "[red]FAIL[/red]"}
    worst = OK
    for c in run_checks(settings, api):
        console.print(f"{tag[c.status]} {c.name}: {c.detail}", highlight=False)
        if c.hint and c.status != OK:
            console.print(f"       -> {c.hint}", style="dim", highlight=False)
        if c.status == FAIL or (c.status == WARN and worst == OK):
            worst = c.status
    raise typer.Exit(1 if worst == FAIL else 0)


@app.command()
def version():
    """Show the version."""
    console.print(f"zayona {__version__}")


if __name__ == "__main__":
    sys.exit(app())
