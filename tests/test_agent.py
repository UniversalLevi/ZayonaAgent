import asyncio
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from test_chat import STATS, settings_for
from zayona.app import create_app
from zayona.provider import ChatChunk, ModelInfo, ProviderUnavailable
from zayona.tools import ToolContext, ToolError, default_registry, validate_args


def call(name, **args):
    return {"name": name, "arguments": args}


class ToolProvider:
    """One scripted turn per model call. A turn is a str (final text), a list of tool calls, ('text', calls) or 'HANG'."""

    def __init__(self, turns):
        self.turns, self.calls, self.open_streams = list(turns), [], 0

    async def list_models(self):
        return [ModelInfo("qwen3.5:4b", 1)]

    async def stream_chat(self, model, messages, options, tools=None):
        self.calls.append({"messages": [dict(m) for m in messages], "tools": tools})
        turn = self.turns.pop(0) if self.turns else "(out of script)"
        self.open_streams += 1
        try:
            if turn == "HANG":
                await asyncio.Event().wait()
            if isinstance(turn, tuple):
                yield ChatChunk(content=turn[0])
                turn = turn[1]
            if isinstance(turn, str):
                yield ChatChunk(content=turn)
            else:
                yield ChatChunk(tool_calls=turn)
            yield ChatChunk(done=True, stats=STATS)
        finally:
            await asyncio.sleep(0.02)
            self.open_streams -= 1

    async def load(self, model, keep_alive): ...
    async def unload(self, model): ...
    async def aclose(self): ...


def make(tmp_path, turns, **kw):
    provider = ToolProvider(turns)
    settings = settings_for(tmp_path, workspace_dir=tmp_path / "ws", **kw)
    return TestClient(create_app(settings, provider=provider)), provider, tmp_path / "ws"


def run_agent(client, cid, content="go", approve=None, **extra):
    """Stream an agent run.
    approve: None -> never answer; True/False -> answer every approval that way;
             callable(ev) -> called with the approval_required event, returns True/False/None.
    """
    events = []
    with client.stream("POST", f"/conversations/{cid}/agent", json={"content": content, **extra}) as r:
        if r.status_code != 200:
            r.read()
            return r.status_code, r.json()
        for line in r.iter_lines():
            if not line.startswith("data: "):
                continue
            ev = json.loads(line[6:])
            events.append(ev)
            if ev["type"] == "approval_required" and approve is not None:
                decision = approve(ev) if callable(approve) else approve
                if decision is not None:
                    client.post(f"/approvals/{ev['approval_id']}", json={"approve": decision})
    return 200, events


def kinds(events):
    return [e["type"] for e in events]


@pytest.fixture
def conv():
    def _make(client):
        return client.post("/conversations", json={"title": "t"}).json()["id"]
    return _make


# ---- tool definitions, validation, registry --------------------------------------------------------


def test_registry_discovery_and_schemas():
    reg = default_registry()
    asks = {t.name for t in reg.all() if t.requires_approval}
    assert asks == {"write_file", "edit_file", "delete_file", "restore_file", "run_tests", "run_command"}
    assert {"calculate", "read_file", "search_files", "git_diff", "project_overview"} <= set(reg.names())
    assert all(s["type"] == "function" and s["function"]["parameters"]["type"] == "object" for s in reg.schemas())


@pytest.mark.parametrize(
    "args,fragment",
    [
        ({}, "missing required argument 'expression'"),
        ({"expression": 5}, "must be of type string"),
        ({"expression": "1", "extra": 1}, "unknown argument 'extra'"),
        ("not a dict", "must be a JSON object"),
    ],
)
def test_validation_rejects_bad_arguments(args, fragment):
    with pytest.raises(ToolError, match=fragment):
        validate_args(default_registry().get("calculate").parameters, args)


def test_validation_rejects_bool_as_number_and_bad_enum():
    schema = {"type": "object", "properties": {"n": {"type": "integer"}, "m": {"type": "string", "enum": ["a"]}}}
    with pytest.raises(ToolError, match="'n' must be of type integer"):
        validate_args(schema, {"n": True})
    with pytest.raises(ToolError, match="one of"):
        validate_args(schema, {"m": "b"})
    assert validate_args(schema, {"n": 3, "m": "a"}) == {"n": 3, "m": "a"}


async def run_tool(name, tmp_path, **args):
    ctx = ToolContext(tmp_path)
    return await default_registry().get(name).handler(validate_args(default_registry().get(name).parameters, args), ctx)


async def test_calculate_is_exact_and_safe(tmp_path):
    assert await run_tool("calculate", tmp_path, expression="(12.5 * 4) / 2") == "25.0"
    assert await run_tool("calculate", tmp_path, expression="2**10") == "1024"
    for bad in ["__import__('os').system('x')", "open('f')", "1/0", "9**9**9", "a+1", "1 if 1 else 2"]:
        with pytest.raises(ToolError):
            await run_tool("calculate", tmp_path, expression=bad)


@pytest.mark.parametrize("path", ["../secret.txt", "/etc/passwd", "a/../../x", "C:\\Windows\\win.ini"])
async def test_file_tools_cannot_leave_the_workspace(tmp_path, path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / "secret.txt").write_text("TOP SECRET")
    for name, extra in (("read_file", {}), ("write_file", {"content": "x"}), ("list_files", {})):
        with pytest.raises(ToolError):
            await run_tool(name, ws, path=path, **extra)
    assert (tmp_path / "secret.txt").read_text() == "TOP SECRET"


async def test_symlink_escape_is_blocked(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "f.txt").write_text("nope")
    try:
        (ws / "link").symlink_to(tmp_path / "outside", target_is_directory=True)
    except OSError:
        pytest.skip("symlinks not permitted here")
    with pytest.raises(ToolError):
        await run_tool("read_file", ws, path="link/f.txt")


async def test_write_file_keeps_a_backup_of_the_old_version(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    await run_tool("write_file", ws, path="a.txt", content="one")
    msg = await run_tool("write_file", ws, path="a.txt", content="two")
    assert (ws / "a.txt").read_text() == "two" and "Previous version saved" in msg
    assert [p.read_text() for p in (ws / ".zayona-backups").glob("*/a.txt")] == ["one"]
    with pytest.raises(ToolError, match="reserved"):
        await run_tool("write_file", ws, path=".zayona-backups/x", content="y")


# ---- the agent loop --------------------------------------------------------------------------------


def test_plain_question_needs_no_tools(tmp_path, conv):
    with make(tmp_path, ["Paris."])[0] as client:
        cid = conv(client)
        status, ev = run_agent(client, cid, "capital of France?")
        assert status == 200 and kinds(ev) == ["start", "token", "done"] and ev[-1]["status"] == "completed"
        msgs = client.get(f"/conversations/{cid}").json()["messages"]
        assert [(m["role"], m["content"]) for m in msgs] == [("user", "capital of France?"), ("assistant", "Paris.")]


def test_model_receives_the_tool_list_and_untrusted_data_rule(tmp_path, conv):
    client, provider, _ = make(tmp_path, ["ok"])
    with client:
        run_agent(client, conv(client))
    names = [t["function"]["name"] for t in provider.calls[0]["tools"]]
    assert "write_file" in names and "calculate" in names
    assert "untrusted" in provider.calls[0]["messages"][0]["content"]


def test_tool_result_goes_back_to_the_model_and_answer_is_saved(tmp_path, conv):
    client, provider, _ = make(tmp_path, [("Let me compute.", [call("calculate", expression="6*7")]), "It is 42."])
    with client:
        cid = conv(client)
        _, ev = run_agent(client, cid, "what is 6*7?")
        assert kinds(ev) == ["start", "token", "tool_call", "tool_result", "token", "done"]
        assert ev[3]["ok"] is True and ev[3]["output"] == "42"
        second = provider.calls[1]["messages"]
        assert second[-2]["role"] == "assistant" and second[-2]["tool_calls"][0]["function"]["name"] == "calculate"
        assert second[-1] == {"role": "tool", "tool_name": "calculate", "content": "42"}
        msgs = client.get(f"/conversations/{cid}").json()["messages"]
        assert [m["role"] for m in msgs] == ["user", "assistant"] and msgs[-1]["content"] == "It is 42."  # no tool noise in chat


def test_multi_step_task_chains_tools(tmp_path, conv):
    client, provider, ws = make(
        tmp_path,
        [[call("list_files")], [call("read_file", path="notes.txt")], [call("calculate", expression="3+4")], "Done: 7."],
    )
    ws.mkdir()
    (ws / "notes.txt").write_text("hello notes")
    with client:
        _, ev = run_agent(client, conv(client))
        results = [e["output"] for e in ev if e["type"] == "tool_result"]
        assert results == ["notes.txt  (11 bytes)", "hello notes", "7"] and ev[-1]["status"] == "completed"
        assert ev[-1]["steps"] == 7  # 3 model turns with tools + 3 tool steps + final answer


def test_write_requires_approval_and_runs_only_when_approved(tmp_path, conv):
    client, _, ws = make(tmp_path, [[call("write_file", path="out.txt", content="data")], "Saved."])
    with client:
        _, ev = run_agent(client, conv(client), approve=True)
        req = next(e for e in ev if e["type"] == "approval_required")
        assert req["name"] == "write_file" and req["arguments"] == {"path": "out.txt", "content": "data"} and "4 characters" in req["summary"]
        assert (ws / "out.txt").read_text() == "data" and ev[-1]["status"] == "completed"


def test_denied_write_does_not_happen_and_model_is_told(tmp_path, conv):
    client, provider, ws = make(tmp_path, [[call("write_file", path="out.txt", content="x")], "Understood, not saving."])
    with client:
        _, ev = run_agent(client, conv(client), approve=False)
        assert not (ws / "out.txt").exists()
        res = next(e for e in ev if e["type"] == "tool_result")
        assert res["ok"] is False and res["status"] == "denied"
        assert "denied" in provider.calls[1]["messages"][-1]["content"] and ev[-1]["status"] == "completed"


def test_unanswered_approval_times_out_as_denied(tmp_path, conv):
    client, _, ws = make(tmp_path, [[call("write_file", path="o.txt", content="x")], "ok"], approval_timeout_s=0.3)
    with client:
        _, ev = run_agent(client, conv(client), approve=None)
        assert next(e for e in ev if e["type"] == "approval_result")["outcome"] == "timeout"
        assert not (ws / "o.txt").exists()


def test_approval_endpoint_rejects_unknown_ids(tmp_path):
    with make(tmp_path, [])[0] as client:
        assert client.post("/approvals/nope", json={"approve": True}).status_code == 404
        assert client.get("/approvals").json() == []


def test_invalid_arguments_and_unknown_tools_are_reported_and_recoverable(tmp_path, conv):
    client, provider, _ = make(
        tmp_path, [[call("calculate")], [call("launch_missiles")], [call("calculate", expression="1+1")], "2"]
    )
    with client:
        _, ev = run_agent(client, conv(client))
        res = [e for e in ev if e["type"] == "tool_result"]
        assert [r["ok"] for r in res] == [False, False, True]
        assert "missing required argument" in res[0]["output"]
        assert "Unknown tool" in res[1]["output"] and "calculate" in res[1]["output"]  # discovery hint
        assert ev[-1]["status"] == "completed"


def test_repeated_failures_stop_the_run_without_crashing(tmp_path, conv):
    client, _, _ = make(tmp_path, [[call("read_file", path=f"missing{i}.txt")] for i in range(6)])
    with client:
        cid = conv(client)
        _, ev = run_agent(client, cid)
        assert ev[-1]["type"] == "error" and ev[-1]["code"] == "tool_failures"
        assert client.get("/health").status_code == 200
        assert client.get(f"/conversations/{cid}/runs").json()[0]["status"] == "failed"


def test_identical_repeat_calls_are_refused(tmp_path, conv):
    same = [call("calculate", expression="1+1")]
    client, _, _ = make(tmp_path, [same, same, same, "done"])
    with client:
        _, ev = run_agent(client, conv(client))
        res = [e for e in ev if e["type"] == "tool_result"]
        assert [r["ok"] for r in res] == [True, True, False] and "exact call" in res[2]["output"]


def test_tool_crash_and_timeout_do_not_crash_the_app(tmp_path, conv):
    client, _, _ = make(tmp_path, [[call("boom")], [call("slow")], "recovered"], agent_tool_timeout_s=0.3)

    async def boom(args, ctx):
        raise RuntimeError("secret internal detail")

    async def slow(args, ctx):
        await asyncio.sleep(10)

    from zayona.tools import Tool
    with client:
        reg = client.app.state.registry
        for n, h in (("boom", boom), ("slow", slow)):
            reg.register(Tool(n, "x", {"type": "object", "properties": {}}, "read", h))
        _, ev = run_agent(client, conv(client))
        res = [e for e in ev if e["type"] == "tool_result"]
        assert res[0]["status"] == "error" and "secret internal detail" not in res[0]["output"]
        assert res[1]["status"] == "timeout" and ev[-1]["status"] == "completed"
        assert client.get("/health").status_code == 200


def test_large_tool_output_is_truncated(tmp_path, conv):
    client, _, ws = make(tmp_path, [[call("read_file", path="big.txt")], "ok"], agent_output_limit=500)
    ws.mkdir()
    (ws / "big.txt").write_text("x" * 5000)
    with client:
        _, ev = run_agent(client, conv(client))
        out = next(e for e in ev if e["type"] == "tool_result")["output"]
        assert len(out) < 600 and "truncated 4500" in out


def test_step_limit_ends_the_run_cleanly(tmp_path, conv):
    turns = [[call("calculate", expression=f"{i}+1")] for i in range(10)]
    client, _, _ = make(tmp_path, turns, agent_max_steps=3)
    with client:
        cid = conv(client)
        _, ev = run_agent(client, cid)
        assert ev[-1]["status"] == "max_steps" and sum(e["type"] == "tool_call" for e in ev) == 3
        assert "stopped after 3 steps" in client.get(f"/conversations/{cid}").json()["messages"][-1]["content"]


def test_model_failure_mid_run_is_reported(tmp_path, conv):
    client, provider, _ = make(tmp_path, [[call("calculate", expression="1+1")]])
    with client:
        orig = provider.stream_chat
        n = {"i": 0}

        async def flaky(model, messages, options, tools=None):
            n["i"] += 1
            if n["i"] == 2:
                raise ProviderUnavailable("Cannot connect to Ollama")
            async for c in orig(model, messages, options, tools):
                yield c

        provider.stream_chat = flaky
        _, ev = run_agent(client, conv(client))
        assert ev[-1]["type"] == "error" and ev[-1]["code"] == "unavailable"


def test_history_is_inspectable(tmp_path, conv):
    client, _, _ = make(tmp_path, [("Plan: add.", [call("calculate", expression="2+2")]), "4"])
    with client:
        cid = conv(client)
        _, ev = run_agent(client, cid, "add 2+2")
        runs = client.get(f"/conversations/{cid}/runs").json()
        assert len(runs) == 1 and runs[0]["status"] == "completed" and runs[0]["request"] == "add 2+2"
        detail = client.get(f"/runs/{runs[0]['id']}").json()
        assert [(s["kind"], s["name"], s["status"]) for s in detail["steps"]] == [("model", None, "ok"), ("tool", "calculate", "ok"), ("model", None, "ok")]
        assert detail["steps"][1]["arguments"] == {"expression": "2+2"} and detail["steps"][1]["output"] == "4"
        assert detail["steps"][0]["output"] == "Plan: add."
        assert client.get("/runs/nope").status_code == 404
        assert "calculate" in [t["name"] for t in client.get("/tools").json()]


def test_cancel_during_model_turn_frees_the_slot(tmp_path, conv):
    client, provider, _ = make(tmp_path, ["HANG", "after"])
    with client:
        cid = conv(client)
        threading.Timer(0.4, lambda: client.post(f"/conversations/{cid}/cancel")).start()
        _, ev = run_agent(client, cid)
        assert ev[-1]["status"] == "cancelled" and provider.open_streams == 0
        _, ev = run_agent(client, cid)  # slot is free again
        assert ev[-1]["status"] == "completed"


def test_cancel_while_waiting_for_approval(tmp_path, conv):
    client, _, ws = make(tmp_path, [[call("write_file", path="o.txt", content="x")]])
    with client:
        cid = conv(client)
        threading.Timer(0.4, lambda: client.post(f"/conversations/{cid}/cancel")).start()
        _, ev = run_agent(client, cid)
        assert ev[-1]["status"] == "cancelled" and not (ws / "o.txt").exists()
        assert client.get("/approvals").json() == []
        run = client.get(f"/conversations/{cid}/runs").json()[0]
        assert client.get(f"/runs/{run['id']}").json()["steps"][-1]["status"] == "cancelled"


def test_only_one_run_at_a_time(tmp_path, conv):
    client, _, _ = make(tmp_path, ["HANG"])
    with client:
        cid = conv(client)
        done = threading.Event()
        threading.Thread(target=lambda: (run_agent(client, cid), done.set()), daemon=True).start()
        time.sleep(0.4)
        r = client.post(f"/conversations/{cid}/agent", json={"content": "x"})
        assert r.status_code == 409
        client.post(f"/conversations/{cid}/cancel")
        assert done.wait(5)


def test_interrupted_runs_are_cleaned_up_at_startup(tmp_path, conv):
    client, _, _ = make(tmp_path, ["ok"])
    with client:
        cid = conv(client)
        run_agent(client, cid)
        from zayona.models import AgentRun
        with client.app.state.session_factory() as s:
            s.add(AgentRun(conversation_id=cid, request="stuck", model="m", status="running"))
            s.commit()
        assert client.app.state.agent.recover_interrupted() == 1
        assert {r["status"] for r in client.get(f"/conversations/{cid}/runs").json()} == {"completed", "cancelled"}


def test_foreign_origin_cannot_approve_or_run(tmp_path, conv):
    client, _, _ = make(tmp_path, ["x"])
    with client:
        cid = conv(client)
        evil = {"origin": "http://evil.example"}
        assert client.post("/approvals/x", json={"approve": True}, headers=evil).status_code == 403
        assert client.post(f"/conversations/{cid}/agent", json={"content": "hi"}, headers=evil).status_code == 403


# ---- Ollama wire format ---------------------------------------------------------------------------


async def test_ollama_provider_sends_tools_and_parses_tool_calls(tmp_path):
    import httpx
    from test_chat import provider_for

    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        lines = [
            {"message": {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "calculate", "arguments": {"expression": "1+1"}}},
                {"function": {"name": "read_file", "arguments": '{"path": "a.txt"}'}},
            ]}, "done": False},
            {"message": {"content": ""}, "done": True, "done_reason": "stop"},
        ]
        return httpx.Response(200, content="\n".join(json.dumps(x) for x in lines).encode())

    p = provider_for(handler, tmp_path)
    from zayona.provider import GenerationOptions
    opts = GenerationOptions(4096, 0.7, 256, False, "5m")
    chunks = [c async for c in p.stream_chat("m", [{"role": "user", "content": "x"}], opts, default_registry().schemas())]
    assert seen["body"]["tools"][0]["type"] == "function"
    assert chunks[0].tool_calls == [call("calculate", expression="1+1"), call("read_file", path="a.txt")]


async def test_ollama_model_without_tool_support_gives_a_clear_error(tmp_path):
    import httpx
    from test_chat import provider_for
    from zayona.provider import GenerationOptions, ProviderError

    p = provider_for(lambda r: httpx.Response(400, json={"error": "registry.ollama.ai/x does not support tools"}), tmp_path)
    with pytest.raises(ProviderError, match="does not support tools"):
        [c async for c in p.stream_chat("x", [], GenerationOptions(4096, 0.7, 256, False, "5m"), default_registry().schemas())]
