"""Tests for Phase 11: MCP (Model Context Protocol) client support.

Uses a tiny bundled test MCP server (tests/fixtures/mcp_echo_server.py) launched as a real
subprocess over stdio, so these exercise the actual protocol round trip, not a mock.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from zayona.mcpclient import MCPManager, mcp_available, tool_name_for, tools_for_server
from zayona.mcpservers import McpServerStore
from zayona.tools import ToolContext, ToolError, ToolRegistry

FIXTURE = str(Path(__file__).parent / "fixtures" / "mcp_echo_server.py")

pytestmark = pytest.mark.skipif(not mcp_available(), reason="mcp package not installed")


# ---- MCPManager: real subprocess round trip --------------------------------------------------


@pytest.fixture
async def manager():
    mgr = MCPManager()
    yield mgr
    await mgr.close_all()


async def test_connect_lists_tools(manager):
    conn = await manager.connect("echo-server", sys.executable, [FIXTURE])
    assert conn.status == "connected"
    names = {t["name"] for t in conn.tools}
    assert names == {"echo", "fail"}


async def test_call_tool_success(manager):
    conn = await manager.connect("echo-server", sys.executable, [FIXTURE])
    result = await conn.call_tool("echo", {"text": "hi"})
    assert result == "echo: hi"


async def test_call_tool_server_side_error_raises_tool_error(manager):
    conn = await manager.connect("echo-server", sys.executable, [FIXTURE])
    with pytest.raises(ToolError, match="deliberate failure"):
        await conn.call_tool("fail", {"reason": "boom"})


async def test_connect_bad_command_reports_error_not_hang(manager):
    conn = await manager.connect("broken", "this-command-does-not-exist-xyz", [])
    assert conn.status == "error"
    assert conn.last_error


async def test_disconnect_then_call_raises(manager):
    conn = await manager.connect("echo-server", sys.executable, [FIXTURE])
    await manager.disconnect("echo-server")
    assert manager.get("echo-server") is None
    with pytest.raises(ToolError, match="not connected"):
        await conn.call_tool("echo", {"text": "x"})


async def test_reconnect_replaces_old_connection(manager):
    await manager.connect("echo-server", sys.executable, [FIXTURE])
    conn2 = await manager.connect("echo-server", sys.executable, [FIXTURE])
    assert manager.get("echo-server") is conn2
    assert conn2.status == "connected"


async def test_close_all(manager):
    await manager.connect("echo-server", sys.executable, [FIXTURE])
    await manager.close_all()
    assert manager.all() == []


# ---- tools_for_server: wrapping into the agent's Tool/ToolRegistry ----------------------------


async def test_tools_for_server_wraps_with_external_category_and_approval(manager):
    conn = await manager.connect("echo-server", sys.executable, [FIXTURE])
    tools = tools_for_server("echo-server", conn)
    names = {t.name for t in tools}
    assert names == {tool_name_for("echo-server", "echo"), tool_name_for("echo-server", "fail")}
    for t in tools:
        assert t.category == "external"
        assert t.requires_approval is True


async def test_tools_for_server_handler_calls_through_to_server(manager):
    conn = await manager.connect("echo-server", sys.executable, [FIXTURE])
    tools = tools_for_server("echo-server", conn)
    echo_tool = next(t for t in tools if t.name == tool_name_for("echo-server", "echo"))
    ctx = ToolContext(workspace=Path("/tmp"), mcp=manager)
    result = await echo_tool.handler({"text": "via registry"}, ctx)
    assert result == "echo: via registry"


async def test_registered_tool_removed_after_disconnect(manager):
    conn = await manager.connect("echo-server", sys.executable, [FIXTURE])
    reg = ToolRegistry()
    for t in tools_for_server("echo-server", conn):
        reg.register(t)
    assert tool_name_for("echo-server", "echo") in reg.names()
    reg.unregister_prefix("mcp__echo-server__")
    assert tool_name_for("echo-server", "echo") not in reg.names()


def test_tool_name_for_format():
    assert tool_name_for("my-server", "do_thing") == "mcp__my-server__do_thing"


# ---- McpServerStore: persisted config --------------------------------------------------------


@pytest.fixture
def engine(tmp_path):
    from zayona.db import init_database
    from zayona.config import Settings

    s = Settings(data_dir=str(tmp_path), secret_key="test" * 8)
    return init_database(s)


@pytest.fixture
def store(engine):
    return McpServerStore(engine)


def test_create_and_get_server(store):
    srv = store.create(name="echo", command="python", args=["server.py"], env={"FOO": "bar"})
    got = store.get(srv.id)
    assert got.name == "echo"
    assert got.command == "python"
    assert got.args == ["server.py"]
    assert got.env == {"FOO": "bar"}
    assert got.status == "disconnected"
    assert got.enabled is True


def test_get_by_name(store):
    store.create(name="echo", command="python")
    srv = store.get_by_name("echo")
    assert srv is not None
    srv2 = store.get_by_name("ghost")
    assert srv2 is None


def test_duplicate_name_rejected(store):
    store.create(name="dup", command="python")
    with pytest.raises(ValueError):
        store.create(name="dup", command="node")


def test_blank_name_rejected(store):
    with pytest.raises(ValueError):
        store.create(name=" ", command="python")


def test_blank_command_rejected(store):
    with pytest.raises(ValueError):
        store.create(name="x", command=" ")


def test_list_servers(store):
    store.create(name="a", command="python")
    store.create(name="b", command="node")
    names = [s.name for s in store.list()]
    assert names == sorted(names)
    assert set(names) == {"a", "b"}


def test_update_server(store):
    srv = store.create(name="a", command="python")
    updated = store.update(srv.id, command="node", args=["x.js"], enabled=False)
    assert updated.command == "node"
    assert updated.args == ["x.js"]
    assert updated.enabled is False


def test_update_unknown_field_rejected(store):
    srv = store.create(name="a", command="python")
    with pytest.raises(ValueError):
        store.update(srv.id, bogus="nope")


def test_update_missing_server_raises(store):
    with pytest.raises(KeyError):
        store.update("no-such-id", command="x")


def test_update_rename_to_duplicate_rejected(store):
    store.create(name="a", command="python")
    b = store.create(name="b", command="node")
    with pytest.raises(ValueError):
        store.update(b.id, name="a")


def test_delete_server(store):
    srv = store.create(name="gone", command="python")
    store.delete(srv.id)
    with pytest.raises(KeyError):
        store.get(srv.id)


def test_delete_missing_raises(store):
    with pytest.raises(KeyError):
        store.delete("no-such-id")


# ---- API endpoints: full connect/disconnect lifecycle through the app ------------------------


@pytest.fixture
def client(tmp_path):
    from fastapi.testclient import TestClient
    from zayona.app import create_app
    from zayona.config import Settings

    s = Settings(data_dir=str(tmp_path), secret_key="test" * 8, default_model="x",
                 ollama_url="http://127.0.0.1:1", ollama_timeout_s=0.2)
    app = create_app(s)
    with TestClient(app) as c:
        yield c


def test_api_create_server_connects_and_registers_tools(client):
    r = client.post("/mcp/servers", json={"name": "echo", "command": sys.executable, "args": [FIXTURE]})
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "connected"
    assert body["tool_count"] == 2

    tool_names = [t["name"] for t in client.get("/tools").json()]
    assert "mcp__echo__echo" in tool_names
    assert "mcp__echo__fail" in tool_names


def test_api_server_tools_endpoint(client):
    r = client.post("/mcp/servers", json={"name": "echo", "command": sys.executable, "args": [FIXTURE]})
    sid = r.json()["id"]
    tools = client.get(f"/mcp/servers/{sid}/tools").json()
    assert {t["name"] for t in tools} == {"echo", "fail"}


def test_api_delete_server_unregisters_tools(client):
    r = client.post("/mcp/servers", json={"name": "echo", "command": sys.executable, "args": [FIXTURE]})
    sid = r.json()["id"]
    assert client.delete(f"/mcp/servers/{sid}").status_code == 204
    tool_names = [t["name"] for t in client.get("/tools").json()]
    assert "mcp__echo__echo" not in tool_names
    assert client.get(f"/mcp/servers/{sid}").status_code == 404


def test_api_disable_server_disconnects(client):
    r = client.post("/mcp/servers", json={"name": "echo", "command": sys.executable, "args": [FIXTURE]})
    sid = r.json()["id"]
    r2 = client.patch(f"/mcp/servers/{sid}", json={"enabled": False})
    assert r2.status_code == 200
    assert r2.json()["status"] == "disconnected"
    tool_names = [t["name"] for t in client.get("/tools").json()]
    assert "mcp__echo__echo" not in tool_names


def test_api_bad_command_reports_error_status(client):
    r = client.post("/mcp/servers", json={"name": "broken", "command": "no-such-command-xyz"})
    assert r.status_code == 201
    assert r.json()["status"] == "error"
    assert r.json()["last_error"]


def test_api_duplicate_name_422(client):
    client.post("/mcp/servers", json={"name": "dup", "command": sys.executable, "args": [FIXTURE]})
    r = client.post("/mcp/servers", json={"name": "dup", "command": sys.executable, "args": [FIXTURE]})
    assert r.status_code == 422


def test_api_reconnect_endpoint(client):
    r = client.post("/mcp/servers", json={"name": "echo", "command": sys.executable, "args": [FIXTURE]})
    sid = r.json()["id"]
    r2 = client.post(f"/mcp/servers/{sid}/reconnect")
    assert r2.status_code == 200
    assert r2.json()["status"] == "connected"


def test_mcp_tool_always_requires_approval(client):
    client.post("/mcp/servers", json={"name": "echo", "command": sys.executable, "args": [FIXTURE]})
    tool = next(t for t in client.get("/tools").json() if t["name"] == "mcp__echo__echo")
    assert tool["requires_approval"] is True
    assert tool["category"] == "external"
