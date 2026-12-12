import io
import socket
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import uvicorn
from rich.console import Console
from typer.testing import CliRunner

import zayona
from test_chat import FakeProvider
from zayona.app import create_app
from zayona.cli import app, resolve_conversation
from zayona.cli_chat import ChatSession, title_from
from zayona.cli_client import CliError
from zayona.config import Settings

runner = CliRunner()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_up(port: int, seconds: float = 10) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            if httpx.get(f"http://127.0.0.1:{port}/ping", timeout=2).status_code == 200:
                return
        except httpx.HTTPError:
            time.sleep(0.1)
    raise RuntimeError("test backend did not start")


# ---- config ---------------------------------------------------------------


def test_default_data_dir_is_anchored_to_the_project_not_the_working_directory():
    expected = Path(zayona.__file__).resolve().parents[2] / "data"
    assert Settings(_env_file=None).data_dir == expected and expected.is_absolute()


# ---- pure helpers -----------------------------------------------------------


def test_title_from_collapses_whitespace_and_truncates():
    assert title_from("  hello \n\n  world ") == "hello world"
    t = title_from("x" * 200)
    assert len(t) == 60 and t.endswith("...")


def test_resolve_conversation_prefixes():
    api = SimpleNamespace(conversations=lambda limit: [{"id": "abc111"}, {"id": "abc222"}, {"id": "zzz333"}])
    assert resolve_conversation(api, "zz") == "zzz333"
    with pytest.raises(CliError, match="matches 2"):
        resolve_conversation(api, "abc")
    with pytest.raises(CliError, match="No conversation"):
        resolve_conversation(api, "nope")


# ---- ChatSession against a fake API ------------------------------------------------


class FakeApi:
    def __init__(self, script=None):
        self.script = script if script is not None else [
            {"type": "start", "model": "m", "context_messages": 1, "dropped_messages": 0},
            {"type": "token", "content": "Hel"},
            {"type": "token", "content": "lo"},
            {"type": "done", "stopped": None, "message_id": 1, "stats": {"tokens": 5, "tokens_per_s": 50.0, "duration_s": 0.1}},
        ]
        self.created, self.bodies, self.cancelled, self.updated, self.deleted, self.unloaded = [], [], [], [], [], []
        self.stream_closed = False
        self.decisions, self.agent_used = [], None
        self.convs = [{"id": "aaaa1111-x", "title": "Old chat", "model": None, "message_count": 2, "updated_at": "2026-01-01T00:00:00Z"}]

    def create_conversation(self, title=None, model=None):
        self.created.append((title, model))
        return {"id": "new-id-1234"}

    def chat_stream(self, cid, body, agent=False):
        self.bodies.append((cid, body))
        self.agent_used = agent
        try:
            for ev in self.script:
                if ev == "INTERRUPT":
                    raise KeyboardInterrupt
                yield ev
        finally:
            self.stream_closed = True

    def decide(self, aid, approve):
        self.decisions.append((aid, approve))
        return {}

    def tools(self):
        return [{"name": "write_file", "category": "write", "requires_approval": True, "description": "Write a file"}]

    def cancel(self, cid):
        self.cancelled.append(cid)
        return {"cancelled": True}

    def models(self):
        return {"default_model": "qwen3.5:4b", "models": [{"name": "qwen3.5:4b", "size_bytes": 1}, {"name": "other:1b", "size_bytes": 1}]}

    def conversations(self, limit=200):
        return self.convs

    def conversation(self, cid):
        return {"id": cid, "title": "Old chat", "model": "other:1b", "messages": [{"role": "user", "content": "q"}, {"role": "assistant", "content": "a"}]}

    def update_conversation(self, cid, title=None, model=None):
        self.updated.append((cid, title, model))

    def delete_conversation(self, cid):
        self.deleted.append(cid)

    def unload(self, model=None):
        self.unloaded.append(model)
        return {"unloaded": model or "qwen3.5:4b"}


def make_session(api=None, **kw):
    buf = io.StringIO()
    console = Console(file=buf, width=100, force_terminal=False, color_system=None)
    api = api or FakeApi()
    return ChatSession(api, console, **kw), api, buf


def test_send_creates_conversation_and_streams_reply():
    s, api, buf = make_session()
    assert s.send("What is  2+2?\nplease") is True
    assert api.created == [("What is 2+2? please", None)]
    assert s.conversation_id == "new-id-1234"
    out = buf.getvalue()
    assert "zayona> Hello" in out and "5 tokens | 50.0 tok/s | 0.1s" in out
    assert api.bodies[0][1] == {"content": "What is  2+2?\nplease"}  # no think/model keys unless chosen
    assert api.stream_closed


def test_send_passes_model_and_think_choices():
    s, api, _ = make_session(model="other:1b", think=True, conversation_id="c1")
    s.send("hi")
    assert api.created == [] and api.bodies[0] == ("c1", {"content": "hi", "model": "other:1b", "think": True})


def test_thinking_stream_is_labelled():
    script = [
        {"type": "start", "dropped_messages": 0},
        {"type": "thinking", "content": "hmm"},
        {"type": "token", "content": "42"},
        {"type": "done", "stopped": None, "stats": {}},
    ]
    s, _, buf = make_session(FakeApi(script), conversation_id="c")
    s.send("q")
    assert "[thinking] hmm" in buf.getvalue() and "[answer] 42" in buf.getvalue()


def test_error_event_is_shown_and_returns_false():
    script = [
        {"type": "start", "dropped_messages": 0},
        {"type": "token", "content": "Par"},
        {"type": "error", "code": "timeout", "message": "Generation exceeded the 300s limit.", "partial_saved": True},
    ]
    s, _, buf = make_session(FakeApi(script), conversation_id="c")
    assert s.send("q") is False
    assert "Error: Generation exceeded" in buf.getvalue() and "part generated so far was saved" in buf.getvalue()


def test_cancelled_done_and_dropped_note():
    script = [
        {"type": "start", "dropped_messages": 3},
        {"type": "token", "content": "x"},
        {"type": "done", "stopped": "cancelled", "stats": {}},
    ]
    s, _, buf = make_session(FakeApi(script), conversation_id="c")
    s.send("q")
    out = buf.getvalue()
    assert "3 older message(s) left out" in out and "(stopped; the text so far was saved)" in out


def test_ctrl_c_during_reply_cancels_and_keeps_session_alive():
    script = [{"type": "start", "dropped_messages": 0}, {"type": "token", "content": "a"}, "INTERRUPT"]
    s, api, buf = make_session(FakeApi(script), conversation_id="c9")
    assert s.send("q") is False
    assert api.cancelled == ["c9"] and api.stream_closed
    assert "(stopped)" in buf.getvalue()
    api.script = FakeApi().script  # the next message works normally
    assert s.send("again") is True


def test_slash_commands():
    confirm = {"answer": False}
    s, api, buf = make_session(conversation_id="aaaa1111-x", confirm=lambda _m: confirm["answer"])
    assert s.handle_command("/help") is False and "/switch" in buf.getvalue()
    s.handle_command("/bogus")
    assert "Unknown command /bogus" in buf.getvalue()
    s.handle_command("/list")
    assert "Old chat" in buf.getvalue() and "aaaa1111*" in buf.getvalue()  # * marks the active one
    s.handle_command("/rename Better title")
    assert api.updated[-1] == ("aaaa1111-x", "Better title", None)
    s.handle_command("/model")
    assert "Installed: qwen3.5:4b, other:1b" in buf.getvalue()
    s.handle_command("/model other:1b")
    assert s.model == "other:1b" and api.updated[-1] == ("aaaa1111-x", None, "other:1b")
    s.handle_command("/model nope")
    assert "'nope' is not installed" in buf.getvalue()
    s.handle_command("/think on")
    assert s.think is True
    s.handle_command("/think maybe")
    assert "Usage: /think" in buf.getvalue()
    s.handle_command("/think default")
    assert s.think is None
    s.handle_command("/unload")
    assert api.unloaded == ["other:1b"]
    s.handle_command("/history 1")
    assert "zayona> a" in buf.getvalue() and "you> q" not in buf.getvalue().split("zayona> a")[0].split("Usage: /think")[-1]
    s.handle_command("/delete")
    assert api.deleted == [] and s.conversation_id == "aaaa1111-x"
    confirm["answer"] = True
    s.handle_command("/delete")
    assert api.deleted == ["aaaa1111-x"] and s.conversation_id is None
    s.handle_command("/new")
    assert s.conversation_id is None
    assert s.handle_command("/exit") is True and s.handle_command("/quit") is True


def test_commands_needing_a_conversation_explain_themselves():
    s, _, buf = make_session()
    for cmd in ("/history", "/rename x", "/delete"):
        s.handle_command(cmd)
    assert buf.getvalue().count("No active conversation yet") == 3


def test_switch_loads_conversation_and_model():
    s, api, buf = make_session()
    s.handle_command("/switch aaaa")
    assert s.conversation_id == "aaaa1111-x" and s.model == "other:1b"
    assert "Switched to: Old chat" in buf.getvalue()
    s.handle_command("/switch")
    assert "Usage: /switch" in buf.getvalue()


def test_repl_loop_handles_blank_ctrl_c_errors_and_eof():
    inputs = iter(["", "   ", KeyboardInterrupt, "/help", "hello", "/exit"])

    def read():
        item = next(inputs)
        if item is KeyboardInterrupt:
            raise KeyboardInterrupt
        return item

    s, api, buf = make_session(read_line=read)
    s.repl()
    out = buf.getvalue()
    assert "use /exit or Ctrl+D" in out and "Hello" in out and len(api.bodies) == 1

    def failing_stream(cid, body, **_kw):
        raise CliError("backend went away")
        yield

    api2 = FakeApi()
    api2.chat_stream = failing_stream
    lines = iter(["hi"])

    def read2():
        try:
            return next(lines)
        except StopIteration:
            raise EOFError

    s2, _, buf2 = make_session(api2, read_line=read2)
    s2.repl()  # must not raise
    assert "Error: backend went away" in buf2.getvalue()


# ---- commands against a live backend (fake model, real HTTP) -----------------------------


@pytest.fixture(scope="module")
def backend(tmp_path_factory):
    data = tmp_path_factory.mktemp("clidata")
    port = free_port()
    settings = Settings(
        data_dir=data, port=port, _env_file=None, ollama_url="http://127.0.0.1:1", ollama_timeout_s=0.2
    )
    provider = FakeProvider(models=("qwen3.5:4b", "other:1b"))
    server = uvicorn.Server(
        uvicorn.Config(create_app(settings, provider=provider), host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    wait_up(port)
    yield SimpleNamespace(data=data, port=port, provider=provider)
    server.should_exit = True
    thread.join(10)


@pytest.fixture
def env(backend, monkeypatch):
    monkeypatch.setenv("ZAYONA_DATA_DIR", str(backend.data))
    monkeypatch.setenv("ZAYONA_PORT", str(backend.port))
    monkeypatch.setenv("ZAYONA_OLLAMA_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("COLUMNS", "200")
    return backend


def run(*args, input=None):
    return runner.invoke(app, list(args), input=input)


def test_status_reports_running_but_degraded_without_ollama(env):
    r = run("status")
    assert r.exit_code == 1  # degraded because Ollama is unreachable in this fixture
    assert "running" in r.output and "unavailable" in r.output and "Database:  ok" in r.output


def test_models_command(env):
    r = run("models")
    assert r.exit_code == 0 and "qwen3.5:4b" in r.output and "other:1b" in r.output and "yes" in r.output


def test_unload_command(env):
    r = run("unload", "other:1b")
    assert r.exit_code == 0 and "Unloaded other:1b" in r.output and env.provider.unloaded[-1] == "other:1b"


def test_chat_message_then_manage_conversations(env):
    r = run("chat", "-m", "First question about cats")
    assert r.exit_code == 0 and "Hello world" in r.output and "tok/s" in r.output
    listing = run("conversations")
    assert "First question about cats" in listing.output
    cid = next(c for c in httpx.get(f"http://127.0.0.1:{env.port}/conversations").json() if c["title"].startswith("First question"))["id"]

    shown = run("conversations", "show", cid[:8])
    assert "you> First question about cats" in shown.output and "zayona> Hello world" in shown.output

    assert run("conversations", "rename", cid[:8], "Cats").exit_code == 0
    assert "Cats" in run("conversations").output

    declined = run("conversations", "delete", cid[:8], input="n\n")
    assert declined.exit_code == 1 and "Not deleted" in declined.output
    assert run("conversations", "delete", cid[:8], "--yes").exit_code == 0
    assert "Cats" not in run("conversations").output


def test_chat_last_continues_and_model_choice_persists(env):
    run("chat", "-m", "Pick a model", "--model", "other:1b")
    assert env.provider.calls[-1]["model"] == "other:1b"
    r = run("chat", "--last", "-m", "and continue")
    assert r.exit_code == 0
    assert env.provider.calls[-1]["model"] == "other:1b"  # remembered from the conversation
    history = [m["content"] for m in env.provider.calls[-1]["messages"]]
    assert "Pick a model" in history and "and continue" in history


def test_chat_with_unknown_model_fails_cleanly(env):
    r = run("chat", "-m", "hi", "--model", "nope:1b")
    assert r.exit_code == 1 and "not installed" in r.output and "Traceback" not in r.output


def test_chat_unknown_conversation_ref(env):
    r = run("chat", "-c", "zzzzzzzz", "-m", "hi")
    assert r.exit_code == 1 and "No conversation id starts with" in r.output


def test_config_and_version_and_doctor(env):
    assert "ZAYONA_PORT" in run("config").output and str(env.port) in run("config").output
    assert "zayona 0.1.0" in run("version").output
    d = run("doctor")
    assert d.exit_code == 1  # Ollama is deliberately unreachable here
    assert "FAIL Ollama" in d.output and "ollama serve" in d.output and "Database: zayona.db: ok" in d.output
    assert "OK  Backend: running" in d.output


def test_commands_say_so_when_backend_is_down(monkeypatch, tmp_path):
    monkeypatch.setenv("ZAYONA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ZAYONA_PORT", str(free_port()))
    for cmd in (["models"], ["conversations"], ["unload"]):
        r = run(*cmd)
        assert r.exit_code == 1 and "backend is not running" in r.output and "zayona start" in r.output
    s = run("status")
    assert s.exit_code == 1 and "not running" in s.output
    assert "not running" in run("stop").output


def test_invalid_configuration_is_one_clean_line(monkeypatch):
    monkeypatch.setenv("ZAYONA_PORT", "not-a-number")
    r = run("status")
    assert r.exit_code == 1 and "Invalid configuration" in r.output and "Traceback" not in r.output
    monkeypatch.setenv("ZAYONA_PORT", "8765")
    monkeypatch.setenv("ZAYONA_OLLAMA_URL", "https://api.openai.com")
    assert "must point at this machine" in run("status").output


# ---- real start/stop lifecycle (spawns the backend as a background process) ------------------


def test_start_status_stop_lifecycle_and_forced_fallback(monkeypatch, tmp_path):
    port = free_port()
    monkeypatch.setenv("ZAYONA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ZAYONA_PORT", str(port))
    monkeypatch.setenv("ZAYONA_OLLAMA_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("ZAYONA_OLLAMA_TIMEOUT_S", "0.2")
    monkeypatch.setenv("COLUMNS", "200")
    try:
        r = run("start")
        assert r.exit_code == 0 and "started" in r.output, r.output
        assert (tmp_path / "zayona.pid").exists() and (tmp_path / "zayona.token").exists()
        first_pid = (tmp_path / "zayona.pid").read_text()
        # Phase 14: autostart (Task Scheduler) runs this same `start` command, possibly
        # racing a manual start -- it must never spawn a second backend process.
        assert "already running" in run("start").output
        assert (tmp_path / "zayona.pid").read_text() == first_pid  # same process, not a duplicate
        assert "running" in run("status").output
        r = run("stop")
        assert r.exit_code == 0 and "stopped cleanly" in r.output
        assert not (tmp_path / "zayona.pid").exists() and not (tmp_path / "zayona.token").exists()
        assert "not running" in run("stop").output

        # Graceful path unavailable (token missing) -> falls back to terminating the process by PID.
        assert run("start").exit_code == 0
        (tmp_path / "zayona.token").unlink()
        r = run("stop")
        assert r.exit_code == 0 and "stopped" in r.output
        assert "not running" in run("status").output
    finally:
        pid_file = tmp_path / "zayona.pid"
        if pid_file.exists():
            import os
            import signal

            try:
                os.kill(int(pid_file.read_text()), signal.SIGKILL)
            except (ProcessLookupError, ValueError):
                pass


def test_start_reports_a_backend_that_crashes_on_startup(monkeypatch, tmp_path):
    (tmp_path / "zayona.db").write_bytes(b"not a database" * 100)
    monkeypatch.setenv("ZAYONA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ZAYONA_PORT", str(free_port()))
    monkeypatch.setenv("ZAYONA_OLLAMA_URL", "http://127.0.0.1:1")
    r = run("start")
    assert r.exit_code == 1 and "exited during startup" in r.output and "zayona.stderr.log" in r.output
    assert not (tmp_path / "zayona.pid").exists()
    assert "not a valid SQLite database" in (tmp_path / "zayona.stderr.log").read_text()


def make_agent_session(script, confirm):
    api = FakeApi(script)
    buf = io.StringIO()
    session = ChatSession(api, Console(file=buf, width=100, force_terminal=False, color_system=None), confirm=confirm, agent=True)
    return api, session, buf


AGENT_SCRIPT = [
    {"type": "start", "run_id": "r1", "model": "m", "tools": ["write_file"]},
    {"type": "tool_call", "call_id": "c1", "name": "write_file", "arguments": {"path": "a.txt", "content": "hi"}, "needs_approval": True, "category": "write"},
    {"type": "approval_required", "approval_id": "ap1", "call_id": "c1", "name": "write_file", "arguments": {"path": "a.txt", "content": "hi"},
     "category": "write", "summary": "Write 2 characters to a.txt", "timeout_s": 120},
    {"type": "tool_result", "call_id": "c1", "name": "write_file", "ok": True, "status": "ok", "output": "Wrote 2 characters to a.txt.", "duration_s": 0.1},
    {"type": "token", "content": "Saved."},
    {"type": "done", "run_id": "r1", "status": "completed", "stopped": None, "message_id": 3, "steps": 3},
]


@pytest.mark.parametrize("answer", [True, False])
def test_agent_mode_asks_before_actions_and_reports_the_answer(answer):
    asked = []
    api, session, buf = make_agent_session(AGENT_SCRIPT, lambda msg: asked.append(msg) or answer)
    assert session.send("save a file") is True
    assert api.agent_used is True and api.decisions == [("ap1", answer)]
    out = buf.getvalue()
    assert "[tool] write_file" in out and "approval needed" in out and "Write 2 characters to a.txt" in out
    assert "Wrote 2 characters" in out and "Saved." in out and len(asked) == 1


def test_agent_commands_toggle_mode_and_list_tools():
    api, session, buf = make_agent_session([], lambda m: False)
    session.agent = False
    session.handle_command("/agent on")
    assert session.agent is True
    session.handle_command("/agent maybe")
    session.handle_command("/tools")
    out = buf.getvalue()
    assert "Usage: /agent on|off" in out and "write_file" in out and "yes" in out


def test_projects_commands(backend, tmp_path, monkeypatch):
    port, data = backend.port, backend.data
    monkeypatch.setenv("ZAYONA_PORT", str(port))
    monkeypatch.setenv("ZAYONA_DATA_DIR", str(data))
    monkeypatch.setenv("COLUMNS", "200")
    repo = tmp_path / "my-repo"
    repo.mkdir()
    r = runner.invoke(app, ["projects", "add", str(repo)])
    assert r.exit_code == 0 and "my-repo" in r.output
    r = runner.invoke(app, ["projects"])
    assert "default" in r.output and "*" in r.output
    assert runner.invoke(app, ["projects", "use", "default"]).exit_code == 0
    r = runner.invoke(app, ["projects", "use", "ghost"])
    assert r.exit_code == 1 and "No project named" in r.output
    assert runner.invoke(app, ["projects", "remove", "my-repo"]).exit_code == 0 and repo.exists()


def test_memory_commands(backend, monkeypatch):
    port, data = backend.port, backend.data
    monkeypatch.setenv("ZAYONA_PORT", str(port))
    monkeypatch.setenv("ZAYONA_DATA_DIR", str(data))
    monkeypatch.setenv("COLUMNS", "200")
    r = runner.invoke(app, ["memory", "add", "user_name", "Deepak", "--tags", "profile,identity"])
    assert r.exit_code == 0 and "user_name" in r.output
    r = runner.invoke(app, ["memory"])
    assert r.exit_code == 0 and "user_name" in r.output and "Deepak" in r.output
    r = runner.invoke(app, ["memory", "show", "user_name"])
    assert r.exit_code == 0 and "Deepak" in r.output and "profile" in r.output
    r = runner.invoke(app, ["memory", "search", "Deepak"])
    assert r.exit_code == 0 and "user_name" in r.output
    r = runner.invoke(app, ["memory", "remove", "user_name"])
    assert r.exit_code == 0 and "Removed" in r.output
    r = runner.invoke(app, ["memory", "show", "user_name"])
    assert r.exit_code == 1


# ---- backup / restore / autostart / uninstall ------------------------------
# These exercise the data folder directly, with no live backend (ApiClient.is_up()
# sees a free port), matching the pattern in test_commands_say_so_when_backend_is_down.


@pytest.fixture
def no_backend_env(monkeypatch, tmp_path):
    monkeypatch.setenv("ZAYONA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ZAYONA_PORT", str(free_port()))
    return tmp_path


def test_backup_then_restore_roundtrip(no_backend_env):
    data = no_backend_env
    ws = data / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "a.txt").write_text("original")

    r = run("backup")
    assert r.exit_code == 0 and "Backup written to" in r.output

    r = run("backups")
    assert r.exit_code == 0 and ".zip" in r.output

    (ws / "a.txt").write_text("changed after backup")
    zip_path = sorted((data / "backups").glob("*.zip"))[0]
    r = run("restore", str(zip_path), "--yes")
    assert r.exit_code == 0 and "Restored" in r.output
    assert (ws / "a.txt").read_text() == "original"


def test_restore_missing_file_fails_cleanly(no_backend_env):
    r = run("restore", str(no_backend_env / "nope.zip"), "--yes")
    assert r.exit_code == 1 and "not found" in r.output


def test_restore_without_yes_asks_first_and_can_be_declined(no_backend_env):
    (no_backend_env / "workspace").mkdir(parents=True, exist_ok=True)
    r = run("backup")
    assert r.exit_code == 0
    zip_path = sorted((no_backend_env / "backups").glob("*.zip"))[0]
    r = run("restore", str(zip_path), input="n\n")
    assert r.exit_code == 1 and "Not restored" in r.output


def test_backups_with_none_yet(no_backend_env):
    r = run("backups")
    assert r.exit_code == 0 and "No backups yet" in r.output


def test_autostart_commands_report_unsupported_on_non_windows(no_backend_env, monkeypatch):
    monkeypatch.setattr("zayona.autostart.os.name", "posix")
    r = run("autostart")
    assert r.exit_code == 0 and "only available on Windows" in r.output
    for sub in ("enable", "disable", "status"):
        r = run("autostart", sub)
        assert r.exit_code == 1 and "Windows" in r.output


def test_autostart_status_reports_disabled_when_no_task_exists(no_backend_env, monkeypatch):
    # On a real Windows machine with no scheduled task yet, `schtasks /query` exits
    # non-zero and status() correctly reports "disabled" rather than raising.
    monkeypatch.setattr("zayona.autostart.os.name", "nt")
    monkeypatch.setattr(
        "zayona.autostart.subprocess.run",
        lambda *a, **k: __import__("subprocess").CompletedProcess(a, 1, stdout="", stderr="ERROR: not found"),
    )
    r = run("autostart")
    assert r.exit_code == 0 and "disabled" in r.output
    r = run("autostart", "status")
    assert r.exit_code == 0 and "disabled" in r.output


def test_uninstall_stops_backend_and_keeps_data_by_default(no_backend_env):
    r = run("uninstall", "--yes")
    assert r.exit_code == 0
    assert "kept" in r.output.lower()
    assert "stopped" in r.output.lower()
    assert no_backend_env.exists()


def test_uninstall_can_wipe_data_when_asked(no_backend_env):
    (no_backend_env / "workspace").mkdir(parents=True, exist_ok=True)
    r = run("uninstall", "--yes", "--wipe-data")
    assert r.exit_code == 0 and "Deleted" in r.output
    assert not no_backend_env.exists()


def test_uninstall_without_wipe_data_flag_keeps_data_even_with_yes(no_backend_env):
    r = run("uninstall", "--yes")
    assert r.exit_code == 0
    assert no_backend_env.exists()
