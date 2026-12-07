"""Tests for Phase 9: memory store and memory tools."""

from __future__ import annotations

import json
import pytest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from zayona.memory import MemoryStore


# ---- fixtures -------------------------------------------------------------------------------


@pytest.fixture
def engine(tmp_path):
    from zayona.db import init_database
    from zayona.config import Settings

    s = Settings(data_dir=str(tmp_path), secret_key="test" * 8)
    return init_database(s)


@pytest.fixture
def mem(engine):
    return MemoryStore(engine)


# ---- basic CRUD -----------------------------------------------------------------------------


def test_store_and_get(mem):
    mem.set("user_name", "Deepa", ["user"])
    e = mem.get("user_name")
    assert e is not None
    assert e["key"] == "user_name"
    assert e["value"] == "Deepa"
    assert "user" in e["tags"]


def test_get_missing_returns_none(mem):
    assert mem.get("no_such_key") is None


def test_update_existing(mem):
    mem.set("lang", "English")
    mem.set("lang", "Telugu", ["preference"])
    e = mem.get("lang")
    assert e["value"] == "Telugu"
    assert "preference" in e["tags"]


def test_delete_existing(mem):
    mem.set("to_remove", "bye")
    assert mem.delete("to_remove") is True
    assert mem.get("to_remove") is None


def test_delete_missing_returns_false(mem):
    assert mem.delete("ghost") is False


def test_list_all(mem):
    mem.set("a", "alpha")
    mem.set("b", "beta", ["x"])
    entries = mem.list()
    keys = [e["key"] for e in entries]
    assert "a" in keys and "b" in keys


def test_list_by_tag(mem):
    mem.set("p1", "v1", ["pref"])
    mem.set("p2", "v2", ["other"])
    mem.set("p3", "v3", ["pref"])
    tagged = mem.list(tag="pref")
    assert all("pref" in e["tags"] for e in tagged)
    assert len(tagged) == 2


def test_search_fts(mem):
    mem.set("hobby", "I enjoy reading science fiction books")
    mem.set("food", "Favourite food is biryani")
    results = mem.search("biryani")
    assert any("food" in r["key"] for r in results)


def test_search_no_match(mem):
    mem.set("x", "some value")
    results = mem.search("zzznomatch")
    assert results == []


def test_context_snippet_empty(mem):
    assert mem.context_snippet() == ""


def test_context_snippet_with_entries(mem):
    mem.set("timezone", "Asia/Kolkata", ["user"])
    snippet = mem.context_snippet()
    assert "timezone" in snippet and "Asia/Kolkata" in snippet


# ---- validation -----------------------------------------------------------------------------


def test_key_too_long(mem):
    with pytest.raises(ValueError, match="key"):
        mem.set("x" * 201, "value")


def test_value_too_long(mem):
    with pytest.raises(ValueError, match="value"):
        mem.set("key", "v" * 8001)


def test_empty_key(mem):
    with pytest.raises(ValueError):
        mem.set("", "value")


# ---- API endpoints --------------------------------------------------------------------------


@pytest.fixture
def client(tmp_path):
    from fastapi.testclient import TestClient
    from zayona.app import create_app
    from zayona.config import Settings
    from zayona.ollama_provider import OllamaProvider

    s = Settings(data_dir=str(tmp_path), secret_key="test" * 8, default_model="x")
    app = create_app(s)
    with TestClient(app) as c:
        yield c


def test_api_store_and_retrieve(client):
    r = client.post("/memory", json={"key": "test_key", "value": "test_val", "tags": ["t1"]})
    assert r.status_code == 201
    assert r.json()["key"] == "test_key"

    r2 = client.get("/memory/test_key")
    assert r2.status_code == 200
    assert r2.json()["value"] == "test_val"


def test_api_list(client):
    client.post("/memory", json={"key": "k1", "value": "v1"})
    client.post("/memory", json={"key": "k2", "value": "v2", "tags": ["x"]})
    r = client.get("/memory")
    assert r.status_code == 200
    keys = [e["key"] for e in r.json()]
    assert "k1" in keys and "k2" in keys


def test_api_search(client):
    client.post("/memory", json={"key": "fruit", "value": "I like mangoes"})
    r = client.get("/memory?q=mangoes")
    assert r.status_code == 200
    assert any("fruit" in e["key"] for e in r.json())


def test_api_delete(client):
    client.post("/memory", json={"key": "del_me", "value": "bye"})
    r = client.delete("/memory/del_me")
    assert r.status_code == 204
    assert client.get("/memory/del_me").status_code == 404


def test_api_missing_404(client):
    assert client.get("/memory/nope").status_code == 404
    assert client.delete("/memory/nope").status_code == 404


# ---- memory tools in agent ------------------------------------------------------------------


def test_memory_tools_registered(client):
    tools = client.get("/tools").json()
    names = [t["name"] for t in tools]
    assert "memory_store" in names
    assert "memory_recall" in names
    assert "memory_delete" in names
    assert "memory_list" in names


def test_memory_store_requires_approval(client):
    tools = client.get("/tools").json()
    t = next(t for t in tools if t["name"] == "memory_store")
    assert t.get("requires_approval") is True


def test_memory_recall_no_approval(client):
    tools = client.get("/tools").json()
    t = next(t for t in tools if t["name"] == "memory_recall")
    assert not t.get("requires_approval")


def test_agent_stores_and_recalls_memory(tmp_path):
    """Agent can store a memory and recall it in a later run."""
    from fastapi.testclient import TestClient
    from test_agent import ToolProvider, call, run_agent
    from test_chat import settings_for
    from zayona.app import create_app

    store_turns = [[call("memory_store", key="user_city", value="Hyderabad")], "done"]
    recall_turns = [[call("memory_recall", query="user_city")], "done"]

    provider = ToolProvider(store_turns)
    s = settings_for(tmp_path, browser_enabled=False)
    with TestClient(create_app(s, provider=provider)) as c:
        cid = c.post("/conversations", json={}).json()["id"]
        code, ev = run_agent(c, cid, "remember city", approve=True)
        assert code == 200, f"Agent request failed: {ev}"
        assert any(e["type"] == "approval_required" and e["name"] == "memory_store" for e in ev)
        # Recall in same session (memory injected into system prompt)
        provider.turns = recall_turns
        cid2 = c.post("/conversations", json={}).json()["id"]
        _, ev2 = run_agent(c, cid2, "what city?")
        tool_results = [e for e in ev2 if e["type"] == "tool_result" and e.get("name") == "memory_recall"]
        assert tool_results and "Hyderabad" in tool_results[0]["output"]
