"""The `zayona` command line interface."""

import functools
import sys
from datetime import datetime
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
from .process import pid_file, start_backend, stop_backend
from . import autostart as autostart_mod
from .backuprestore import create_backup, inspect_backup, list_backups, restore_backup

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


webui_app = typer.Typer(help="Manage Open WebUI, Zayona's chat frontend.", invoke_without_command=True)
app.add_typer(webui_app, name="webui")


@webui_app.callback()
def webui_root(ctx: typer.Context):
    if ctx.invoked_subcommand is None:
        webui_status()


@webui_app.command("install-help")
def webui_install_help():
    """Print exact steps to install Open WebUI safely, in its own virtual environment."""
    console.print(
        "Open WebUI pins exact versions of fastapi/pydantic/starlette/uvicorn/httpx that conflict "
        "with Zayona's own -- installing it into Zayona's .venv (or your global Python, if that's "
        "also where 'zayona' resolves from) will silently downgrade and can break Zayona's backend. "
        "Give it a separate virtual environment instead:\n"
    )
    console.print(
        "  py -3.12 -m venv ..\\zayona-webui-venv\n"
        "  ..\\zayona-webui-venv\\Scripts\\pip install open-webui\n"
        "  ..\\zayona-webui-venv\\Scripts\\open-webui.exe serve --port 8766\n"
    )
    console.print(
        "That last line is what `zayona webui start` runs for you automatically once "
        "..\\zayona-webui-venv\\Scripts is on your PATH (or set ZAYONA_OPEN_WEBUI_EXE to its "
        "full path). Leave Zayona's own .venv untouched."
    )


@webui_app.command("start")
@cli_command
def webui_start(
    open_browser: bool = typer.Option(True, "--open/--no-open", help="Open Open WebUI in your browser."),
):
    """Start Open WebUI and the Zayona backend it talks to.

    Open WebUI must be installed in its OWN virtual environment (never Zayona's .venv -- see
    `zayona webui install-help` or the README) because it pins conflicting dependency versions.
    """
    import webbrowser

    from . import webui as webui_mod

    settings = load_settings()
    start_backend(settings, ApiClient(settings))
    try:
        started, pid = webui_mod.start(settings)
    except webui_mod.WebUIError as e:
        raise CliError(str(e)) from None
    url = f"http://127.0.0.1:{settings.webui_port}/"
    if started:
        console.print(f"Open WebUI started (PID {pid}) at {url}")
    else:
        console.print(f"Open WebUI is already running at {url}")
    console.print(
        "First time only: open Admin Panel -> Settings -> Functions in Open WebUI and import "
        "openwebui/zayona_pipe.py, then pick \"Zayona Agent\" as your model to chat through the agent "
        "(tools, approvals, memory and skills). Without that, Open WebUI's own Ollama connection works "
        "for plain chat but skips Zayona entirely."
    )
    if open_browser and not webbrowser.open(url):
        console.print("[yellow]Could not open a browser automatically; open the address above yourself.[/yellow]")


@webui_app.command("stop")
@cli_command
def webui_stop():
    """Stop Open WebUI (leaves the Zayona backend running; use `zayona stop` for that)."""
    from . import webui as webui_mod

    settings = load_settings()
    try:
        result = webui_mod.stop(settings)
    except webui_mod.WebUIError as e:
        raise CliError(str(e)) from None
    console.print(
        {"not running": "Open WebUI is not running.", "stopped": "Open WebUI stopped cleanly.",
         "forced": "Open WebUI did not exit in time and was force-stopped."}[result]
    )


@webui_app.command("status")
@cli_command
def webui_status():
    """Show whether Open WebUI is installed and running."""
    from . import webui as webui_mod

    settings = load_settings()
    st = webui_mod.status(settings)
    if not st.installed:
        if settings.open_webui_exe:
            console.print(
                f"[yellow]ZAYONA_OPEN_WEBUI_EXE is set to '{settings.open_webui_exe}', but that "
                "file doesn't exist.[/yellow] Fix the path, or unset it to fall back to PATH."
            )
        else:
            console.print("[yellow]Open WebUI is not installed (or not found).[/yellow] Run: zayona webui install-help")
        return
    console.print(f"Will launch: {st.exe}")
    if st.running:
        console.print(f"Open WebUI: [green]running[/green] at {st.url}")
    else:
        console.print("Open WebUI: [red]not running[/red]. Start it with: zayona webui start")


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


memory_app = typer.Typer(help="Facts and preferences the agent has stored.", invoke_without_command=True)
app.add_typer(memory_app, name="memory")


def _print_memory(entries: list[dict]) -> None:
    table = _table("Key", "Value", "Tags")
    for e in entries:
        value = e["value"] if len(e["value"]) <= 80 else e["value"][:77] + "..."
        table.add_row(e["key"], value, ", ".join(e["tags"]))
    console.print(table)


@memory_app.callback()
@cli_command
def memory_list(ctx: typer.Context, tag: str = typer.Option("", "--tag", help="Only entries with this tag.")):
    """List stored memories."""
    if ctx.invoked_subcommand is None:
        _print_memory(ApiClient(load_settings()).memory_list(tag))


@memory_app.command("search")
@cli_command
def memory_search(query: str = typer.Argument(...)):
    """Search memories (keyword + semantic, if an embedding model is configured)."""
    _print_memory(ApiClient(load_settings()).memory_search(query))


@memory_app.command("show")
@cli_command
def memory_show(key: str = typer.Argument(...)):
    """Show one memory's full value."""
    e = ApiClient(load_settings()).memory_get(key)
    console.print(f"[bold]{e['key']}[/bold]  {', '.join(e['tags'])}")
    console.print(e["value"])


@memory_app.command("add")
@cli_command
def memory_add(
    key: str = typer.Argument(..., help="Short, unique key (e.g. user_name)."),
    value: str = typer.Argument(..., help="The value to remember."),
    tags: str = typer.Option("", "--tags", help="Comma-separated tags."),
):
    """Save (or overwrite) a memory."""
    api = ApiClient(load_settings())
    tag_list = [t.strip() for t in tags.split(",") if t.strip()]
    e = api.memory_set(key, value, tag_list)
    console.print(f"Saved memory '{e['key']}'.")


@memory_app.command("remove")
@cli_command
def memory_remove(key: str = typer.Argument(...)):
    """Delete a memory."""
    ApiClient(load_settings()).memory_delete(key)
    console.print(f"Removed memory '{key}'.")


skills_app = typer.Typer(help="Reusable prompt templates the agent can load by name.", invoke_without_command=True)
app.add_typer(skills_app, name="skills")


def _print_skills(skills: list[dict]) -> None:
    table = _table("Name", "Description", "Tools")
    for sk in skills:
        table.add_row(sk["name"], sk["description"] or "-", ", ".join(sk["tools"]) or "(all)")
    console.print(table)


@skills_app.callback()
@cli_command
def skills_list(ctx: typer.Context):
    """List saved skills."""
    if ctx.invoked_subcommand is None:
        _print_skills(ApiClient(load_settings()).skills())


@skills_app.command("add")
@cli_command
def skills_add(
    name: str = typer.Argument(..., help="Short, unique name."),
    prompt: str = typer.Argument(..., help="The instructions this skill gives the agent."),
    description: str = typer.Option("", "--description", "-d"),
):
    """Save a new skill."""
    api = ApiClient(load_settings())
    sk = api.create_skill(name, prompt, description)
    console.print(f"Saved skill '{sk['name']}' ({sk['id'][:8]}).")


@skills_app.command("show")
@cli_command
def skills_show(name: str = typer.Argument(...)):
    """Show one skill's full prompt."""
    api = ApiClient(load_settings())
    matches = [s for s in api.skills() if s["name"] == name or s["id"].startswith(name)]
    if not matches:
        raise CliError(f"No skill named or starting with '{name}'.")
    sk = matches[0]
    console.print(f"[bold]{sk['name']}[/bold]  {sk['description']}")
    console.print(sk["prompt"])
    if sk["tools"]:
        console.print(f"[dim]Allowed tools: {', '.join(sk['tools'])}[/dim]")


@skills_app.command("remove")
@cli_command
def skills_remove(name: str = typer.Argument(...)):
    """Delete a saved skill."""
    api = ApiClient(load_settings())
    matches = [s for s in api.skills() if s["name"] == name or s["id"].startswith(name)]
    if not matches:
        raise CliError(f"No skill named or starting with '{name}'.")
    api.delete_skill(matches[0]["id"])
    console.print(f"Removed skill '{matches[0]['name']}'.")


tasks_app = typer.Typer(help="Scheduled agent tasks (run on an interval, daily, or once).", invoke_without_command=True)
app.add_typer(tasks_app, name="tasks")


def _print_tasks(tasks: list[dict]) -> None:
    table = _table("", "Name", "Schedule", "Next run", "Last status")
    for t in tasks:
        if t["schedule_type"] == "interval":
            sched = f"every {t['interval_s']}s"
        elif t["schedule_type"] == "daily":
            sched = f"daily at {t['time_of_day']}"
        else:
            sched = f"once at {t['run_at']}"
        table.add_row(
            "*" if t["enabled"] else "",
            t["name"], sched,
            local_time(t["next_run_at"]) if t["next_run_at"] else "-",
            t["last_status"] or "-",
        )
    console.print(table)


@tasks_app.callback()
@cli_command
def tasks_list(ctx: typer.Context):
    """List scheduled tasks (enabled ones are marked *)."""
    if ctx.invoked_subcommand is None:
        _print_tasks(ApiClient(load_settings()).tasks())


@tasks_app.command("add")
@cli_command
def tasks_add(
    name: str = typer.Argument(..., help="Short name for this task."),
    prompt: str = typer.Argument(..., help="What to ask the agent to do."),
    every: int | None = typer.Option(None, "--every", help="Run every N seconds."),
    daily: str | None = typer.Option(None, "--daily", help="Run once a day at HH:MM (24h, local time is converted to UTC by the backend)."),
    model: str | None = typer.Option(None, "--model"),
):
    """Create a scheduled task. Use exactly one of --every or --daily."""
    if bool(every) == bool(daily):
        raise CliError("Specify exactly one of --every SECONDS or --daily HH:MM.")
    schedule_type = "interval" if every else "daily"
    api = ApiClient(load_settings())
    t = api.create_task(
        name=name, prompt=prompt, schedule_type=schedule_type,
        interval_s=every, time_of_day=daily, model=model,
    )
    console.print(f"Scheduled '{t['name']}' ({schedule_type}).")


@tasks_app.command("enable")
@cli_command
def tasks_enable(name: str = typer.Argument(...)):
    """Turn a scheduled task back on."""
    api = ApiClient(load_settings())
    matches = [t for t in api.tasks() if t["name"] == name or t["id"].startswith(name)]
    if not matches:
        raise CliError(f"No task named or starting with '{name}'.")
    api.update_task(matches[0]["id"], enabled=True)
    console.print(f"Enabled '{matches[0]['name']}'.")


@tasks_app.command("disable")
@cli_command
def tasks_disable(name: str = typer.Argument(...)):
    """Pause a scheduled task without deleting it."""
    api = ApiClient(load_settings())
    matches = [t for t in api.tasks() if t["name"] == name or t["id"].startswith(name)]
    if not matches:
        raise CliError(f"No task named or starting with '{name}'.")
    api.update_task(matches[0]["id"], enabled=False)
    console.print(f"Disabled '{matches[0]['name']}'.")


@tasks_app.command("remove")
@cli_command
def tasks_remove(name: str = typer.Argument(...)):
    """Delete a scheduled task."""
    api = ApiClient(load_settings())
    matches = [t for t in api.tasks() if t["name"] == name or t["id"].startswith(name)]
    if not matches:
        raise CliError(f"No task named or starting with '{name}'.")
    api.delete_task(matches[0]["id"])
    console.print(f"Removed '{matches[0]['name']}'.")


@app.command()
@cli_command
def notifications(unread: bool = typer.Option(False, "--unread", help="Only show unread notifications.")):
    """Show recent notifications (e.g. results from scheduled tasks)."""
    api = ApiClient(load_settings())
    notes = api.notifications(unread_only=unread)
    if not notes:
        console.print("[dim]No notifications.[/dim]")
        return
    table = _table("", "When", "Title", "Body")
    for n in notes:
        table.add_row("" if n["read"] else "*", local_time(n["created_at"]), n["title"], n["body"][:80])
    console.print(table)
    api.mark_all_notifications_read()


mcp_app = typer.Typer(help="Connect external MCP (Model Context Protocol) servers to extend the agent's tools.", invoke_without_command=True)
app.add_typer(mcp_app, name="mcp")


def _print_mcp_servers(servers: list[dict]) -> None:
    table = _table("", "Name", "Command", "Status", "Tools")
    for s in servers:
        cmd = " ".join([s["command"], *s["args"]])
        status = s["status"] if s["status"] != "error" else f"error: {s['last_error']}"
        table.add_row("*" if s["enabled"] else "", s["name"], cmd, status, str(s["tool_count"]))
    console.print(table)


@mcp_app.callback()
@cli_command
def mcp_list(ctx: typer.Context):
    """List configured MCP servers (enabled ones are marked *)."""
    if ctx.invoked_subcommand is None:
        _print_mcp_servers(ApiClient(load_settings()).mcp_servers())


@mcp_app.command("add")
@cli_command
def mcp_add(
    name: str = typer.Argument(..., help="Short, unique name for this server."),
    command: str = typer.Argument(..., help="Executable to launch, e.g. 'python' or 'npx'."),
    args: list[str] = typer.Argument(None, help="Arguments for the command, e.g. a server script path."),
):
    """Connect to an MCP server (launched as a subprocess over stdio). Its tools are added to
    the agent's tool list, always requiring your approval since it's external code."""
    api = ApiClient(load_settings())
    srv = api.create_mcp_server(name, command, args or [])
    if srv["status"] == "connected":
        console.print(f"Connected to '{srv['name']}' — {srv['tool_count']} tool(s) available.")
    else:
        console.print(f"[yellow]'{srv['name']}' added but not connected: {srv['last_error']}[/yellow]")


@mcp_app.command("tools")
@cli_command
def mcp_tools(name: str = typer.Argument(...)):
    """List the tools one connected MCP server exposes."""
    api = ApiClient(load_settings())
    matches = [s for s in api.mcp_servers() if s["name"] == name or s["id"].startswith(name)]
    if not matches:
        raise CliError(f"No MCP server named or starting with '{name}'.")
    tools = api.mcp_server_tools(matches[0]["id"])
    if not tools:
        console.print("[dim]No tools (server may not be connected).[/dim]")
        return
    table = _table("Tool", "Description")
    for t in tools:
        table.add_row(t["name"], t["description"])
    console.print(table)


@mcp_app.command("reconnect")
@cli_command
def mcp_reconnect(name: str = typer.Argument(...)):
    """Reconnect to an MCP server (e.g. after it was restarted)."""
    api = ApiClient(load_settings())
    matches = [s for s in api.mcp_servers() if s["name"] == name or s["id"].startswith(name)]
    if not matches:
        raise CliError(f"No MCP server named or starting with '{name}'.")
    srv = api.reconnect_mcp_server(matches[0]["id"])
    console.print(f"{srv['name']}: {srv['status']}" + (f" ({srv['last_error']})" if srv["last_error"] else ""))


@mcp_app.command("remove")
@cli_command
def mcp_remove(name: str = typer.Argument(...)):
    """Disconnect and forget an MCP server."""
    api = ApiClient(load_settings())
    matches = [s for s in api.mcp_servers() if s["name"] == name or s["id"].startswith(name)]
    if not matches:
        raise CliError(f"No MCP server named or starting with '{name}'.")
    api.delete_mcp_server(matches[0]["id"])
    console.print(f"Removed '{matches[0]['name']}'.")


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
@cli_command
def backup(
    out: Path | None = typer.Option(None, "--out", "-o", help="Write to this path instead of data/backups/."),
):
    """Back up the database, workspace, and .env into a single zip file."""
    settings = load_settings()
    dest = create_backup(settings, out)
    size_mb = dest.stat().st_size / 1e6
    console.print(f"Backup written to {dest} ({size_mb:.1f} MB)")


@app.command("backups")
@cli_command
def backups_cmd():
    """List backups in data/backups/."""
    settings = load_settings()
    backups = list_backups(settings)
    if not backups:
        console.print("No backups yet. Create one with: zayona backup")
        return
    table = _table("File", "Size", "Created")
    for b in backups:
        st = b.stat()
        created = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
        table.add_row(b.name, f"{st.st_size / 1e6:.1f} MB", created)
    console.print(table)


@app.command()
@cli_command
def restore(
    path: Path = typer.Argument(..., help="A backup zip file (see: zayona backups)."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask first."),
):
    """Restore the database and workspace from a backup zip, replacing the current ones."""
    settings = load_settings()
    api = ApiClient(settings)
    if not path.is_file():
        raise CliError(f"Backup file not found: {path}")
    info = inspect_backup(path)
    console.print(
        f"This backup has: database={'yes' if info['has_database'] else 'no'}, "
        f"{info['workspace_files']} workspace file(s), .env={'yes' if info['has_env'] else 'no'}."
    )
    if not yes and not typer.confirm(
        "This will REPLACE your current database and workspace. Continue?", default=False
    ):
        console.print("Not restored.")
        raise typer.Exit(1)
    if api.is_up():
        console.print("[dim]Stopping the backend first...[/dim]")
        stop_backend(settings, api)
    restored = restore_backup(settings, path)
    parts = []
    if restored["database"]:
        parts.append("database")
    if restored["workspace_files"]:
        parts.append(f"{restored['workspace_files']} workspace file(s)")
    if restored["env"]:
        parts.append(".env")
    console.print(f"Restored: {', '.join(parts) if parts else 'nothing (the backup was empty)'}.")
    console.print("Start the backend again with: zayona start")


autostart_app = typer.Typer(
    help="Start the backend automatically when you log in (Windows Task Scheduler).",
    invoke_without_command=True,
)
app.add_typer(autostart_app, name="autostart")


@autostart_app.callback()
@cli_command
def autostart_default(ctx: typer.Context):
    """Show whether autostart is enabled (or use a subcommand)."""
    if ctx.invoked_subcommand is not None:
        return
    try:
        console.print(f"Autostart is [bold]{autostart_mod.status()}[/bold].")
    except autostart_mod.AutostartUnsupported as e:
        console.print(f"[yellow]{e}[/yellow]")


@autostart_app.command("enable")
@cli_command
def autostart_enable():
    """Start Zayona automatically at login."""
    try:
        console.print(autostart_mod.enable())
    except autostart_mod.AutostartUnsupported as e:
        raise CliError(str(e)) from None
    except RuntimeError as e:
        raise CliError(str(e)) from None


@autostart_app.command("disable")
@cli_command
def autostart_disable():
    """Stop starting Zayona automatically at login."""
    try:
        console.print(autostart_mod.disable())
    except autostart_mod.AutostartUnsupported as e:
        raise CliError(str(e)) from None
    except RuntimeError as e:
        raise CliError(str(e)) from None


@autostart_app.command("status")
@cli_command
def autostart_status():
    """Show whether autostart is enabled."""
    try:
        console.print(autostart_mod.status())
    except autostart_mod.AutostartUnsupported as e:
        raise CliError(str(e)) from None


@app.command()
@cli_command
def uninstall(
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask first."),
    wipe_data: bool = typer.Option(False, "--wipe-data", help="Also permanently delete the data folder (database, workspace, backups, logs)."),
):
    """Stop the backend, disable autostart, and optionally delete all local data."""
    settings = load_settings()
    api = ApiClient(settings)

    if api.is_up():
        result = stop_backend(settings, api)
        console.print(
            {"not running": "Backend was not running.", "graceful": "Backend stopped.",
             "forced": "Backend did not exit in time and was force-stopped."}[result]
        )

    try:
        console.print(autostart_mod.disable())
    except autostart_mod.AutostartUnsupported:
        pass  # nothing to disable off Windows
    except RuntimeError as e:
        console.print(f"[yellow]Could not disable autostart: {e}[/yellow]")

    pidf = pid_file(settings)
    pidf.unlink(missing_ok=True)

    if wipe_data:
        if not yes and not typer.confirm(
            f"Permanently delete {settings.data_dir} (database, workspace, backups, logs)?", default=False
        ):
            console.print("Data folder kept. Uninstall finished without deleting data.")
            return
        import shutil as _shutil

        if settings.data_dir.exists():
            _shutil.rmtree(settings.data_dir)
        console.print(f"Deleted {settings.data_dir}.")
    else:
        console.print(f"Your data is kept at {settings.data_dir}. Pass --wipe-data to delete it too.")

    console.print("Zayona has been stopped and will no longer start automatically.")


@app.command()
def version():
    """Show the version."""
    console.print(f"zayona {__version__}")


if __name__ == "__main__":
    sys.exit(app())
