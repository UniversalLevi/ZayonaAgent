"""Tests for the read-only /filesystem/* REST endpoints (dashboard Filesystem page)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from zayona.app import create_app
from zayona.config import Settings


def make_settings(tmp_path) -> Settings:
    return Settings(data_dir=tmp_path, _env_file=None, ollama_url="http://127.0.0.1:1", ollama_timeout_s=0.2)


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(make_settings(tmp_path))) as c:
        yield c, tmp_path


@pytest.fixture
def workspace(client):
    c, data_dir = client
    ws = data_dir / "workspace"
    ws.mkdir(parents=True, exist_ok=True)
    return c, ws


# ---- tree -------------------------------------------------------------------------------------


def test_workspace_root_exists_on_a_fresh_install(client):
    """On a brand-new install nothing has created data_dir/workspace yet; the app must create it at
    startup so the Filesystem page (and the agent's own file tools) see an empty folder, not a 404."""
    c, data_dir = client
    assert (data_dir / "workspace").is_dir()
    r = c.get("/filesystem/tree", params={"path": ""})
    assert r.status_code == 200
    assert r.json() == {"path": "", "entries": []}


def test_tree_lists_workspace_root(workspace):
    c, ws = workspace
    (ws / "a.txt").write_text("hello", encoding="utf-8")
    (ws / "sub").mkdir()
    for p in ("", "/"):
        r = c.get("/filesystem/tree", params={"path": p})
        assert r.status_code == 200
        body = r.json()
        names = {e["name"]: e for e in body["entries"]}
        assert "a.txt" in names and names["a.txt"]["is_dir"] is False and names["a.txt"]["size"] == 5
        assert "sub" in names and names["sub"]["is_dir"] is True and names["sub"]["size"] is None
        assert "modified_at" in names["a.txt"]


def test_tree_lists_subdirectory(workspace):
    c, ws = workspace
    (ws / "sub").mkdir()
    (ws / "sub" / "nested.txt").write_text("x", encoding="utf-8")
    r = c.get("/filesystem/tree", params={"path": "sub"})
    assert r.status_code == 200
    body = r.json()
    assert body["path"] == "sub"
    assert [e["name"] for e in body["entries"]] == ["nested.txt"]


def test_tree_rejects_path_escaping_workspace(workspace):
    c, _ws = workspace
    r = c.get("/filesystem/tree", params={"path": "../../etc"})
    assert r.status_code == 400


def test_tree_404_for_missing_path(workspace):
    c, _ws = workspace
    r = c.get("/filesystem/tree", params={"path": "does/not/exist"})
    assert r.status_code == 404


def test_tree_400_when_path_is_a_file(workspace):
    c, ws = workspace
    (ws / "a.txt").write_text("hello", encoding="utf-8")
    r = c.get("/filesystem/tree", params={"path": "a.txt"})
    assert r.status_code == 400


def test_tree_hides_sensitive_files(workspace):
    c, ws = workspace
    (ws / ".env").write_text("SECRET=1", encoding="utf-8")
    (ws / "id_rsa").write_text("private", encoding="utf-8")
    (ws / "normal.txt").write_text("ok", encoding="utf-8")
    r = c.get("/filesystem/tree", params={"path": ""})
    names = {e["name"] for e in r.json()["entries"]}
    assert names == {"normal.txt"}


# ---- file -------------------------------------------------------------------------------------


def test_file_reads_text_file(workspace):
    c, ws = workspace
    (ws / "a.txt").write_text("hello world", encoding="utf-8")
    r = c.get("/filesystem/file", params={"path": "a.txt"})
    assert r.status_code == 200
    body = r.json()
    assert body["content"] == "hello world"
    assert body["size"] == 11
    assert body["path"] == "a.txt"
    assert "modified_at" in body


def test_file_rejects_path_escaping_workspace(workspace):
    c, _ws = workspace
    r = c.get("/filesystem/file", params={"path": "../../etc/passwd"})
    assert r.status_code == 400


def test_file_rejects_blocklisted_sensitive_file(workspace):
    c, ws = workspace
    (ws / ".env").write_text("SECRET=supersecret", encoding="utf-8")
    r = c.get("/filesystem/file", params={"path": ".env"})
    assert r.status_code == 404


def test_file_rejects_binary_file_gracefully(workspace):
    c, ws = workspace
    (ws / "bin.dat").write_bytes(b"\x00\x01\x02\xff\xfe")
    r = c.get("/filesystem/file", params={"path": "bin.dat"})
    assert r.status_code == 415


def test_file_rejects_oversized_file_gracefully(workspace):
    c, ws = workspace
    (ws / "big.txt").write_bytes(b"a" * 1_000_001)
    r = c.get("/filesystem/file", params={"path": "big.txt"})
    assert r.status_code == 413


def test_file_404_for_missing_path(workspace):
    c, _ws = workspace
    r = c.get("/filesystem/file", params={"path": "nope.txt"})
    assert r.status_code == 404


def test_file_400_when_path_is_a_directory(workspace):
    c, ws = workspace
    (ws / "sub").mkdir()
    r = c.get("/filesystem/file", params={"path": "sub"})
    assert r.status_code == 400
