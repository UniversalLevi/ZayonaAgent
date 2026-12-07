import io
import json

import pytest
from fastapi.testclient import TestClient
from rich.console import Console
from typer.testing import CliRunner

from test_chat import FakeProvider
from zayona.app import create_app
from zayona.cli import app as cli_app
from zayona.cli_chat import ChatSession
from zayona.config import Settings


def settings_for(tmp_path, **kw) -> Settings:
    return Settings(
        data_dir=tmp_path,
        _env_file=None,
        ollama_url="http://127.0.0.1:1",
        ollama_timeout_s=0.2,
        dashboard_dir=tmp_path / "no-dashboard",
        **kw,
    )


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(settings_for(tmp_path), provider=FakeProvider())) as c:
        yield c


# ---- Host header (DNS rebinding) --------------------------------------------------


@pytest.mark.parametrize("host", ["127.0.0.1:8765", "localhost:8765", "localhost", "[::1]:8765", "127.0.0.1"])
def test_local_hosts_are_answered(client, host):
    assert client.get("/health", headers={"host": host}).status_code == 200


@pytest.mark.parametrize(
    "host", ["evil.example", "evil.example:8765", "127.0.0.1.evil.example", "localhost.evil.example:8765", "192.168.1.5:8765", ""]
)
def test_foreign_hosts_are_refused(client, host):
    r = client.get("/health", headers={"host": host})
    assert r.status_code == 403 and "local" in r.json()["detail"]


def test_rebinding_cannot_reach_chat_or_shutdown(client):
    for method, url in (("post", "/conversations"), ("post", "/admin/shutdown"), ("get", "/conversations")):
        assert getattr(client, method)(url, headers={"host": "evil.example:8765"}).status_code == 403


# ---- Origin header (cross-site requests from the browser) ---------------------------------


@pytest.mark.parametrize("origin", ["http://evil.example", "https://127.0.0.1:5173", "http://localhost:9999", "http://localhost", "null"])
def test_state_changing_requests_from_foreign_origins_are_refused(client, origin):
    r = client.post("/conversations", json={}, headers={"origin": origin})
    assert r.status_code == 403 and "cross-site" in r.json()["detail"]
    assert client.get("/conversations").json() == []  # nothing was created


@pytest.mark.parametrize("origin", ["http://127.0.0.1:8765", "http://localhost:8765", "http://localhost:5173", "http://127.0.0.1:4173"])
def test_own_pages_and_dev_server_may_write(client, origin):
    assert client.post("/conversations", json={}, headers={"origin": origin}).status_code == 201


def test_non_browser_clients_without_origin_are_unaffected(client):
    assert client.post("/conversations", json={}).status_code == 201
    assert client.delete("/conversations/none").status_code == 404  # reaches the app (not blocked)


def test_foreign_origin_cannot_chat_delete_or_patch(client):
    cid = client.post("/conversations", json={}).json()["id"]
    evil = {"origin": "http://evil.example"}
    assert client.post(f"/conversations/{cid}/chat", json={"content": "x"}, headers=evil).status_code == 403
    assert client.patch(f"/conversations/{cid}", json={"title": "pwned"}, headers=evil).status_code == 403
    assert client.delete(f"/conversations/{cid}", headers=evil).status_code == 403
    assert client.post("/models/unload", json={}, headers=evil).status_code == 403
    assert client.get(f"/conversations/{cid}").json()["title"] == "New conversation"


def test_reads_never_grant_cross_origin_access(client):
    r = client.get("/conversations", headers={"origin": "http://evil.example"})
    assert "access-control-allow-origin" not in r.headers  # browser will not expose the response


def test_streaming_chat_still_works_through_the_middleware(client):
    cid = client.post("/conversations", json={}).json()["id"]
    with client.stream("POST", f"/conversations/{cid}/chat", json={"content": "hi"}, headers={"origin": "http://localhost:5173"}) as r:
        events = [json.loads(line[6:]) for line in r.iter_lines() if line.startswith("data: ")]
    assert events[-1]["type"] == "done"


def test_ping_is_instant_and_independent_of_ollama(client):
    # Ollama is unreachable in this fixture; /ping must still answer (a busy Ollama once made the CLI think the backend was down).
    assert client.get("/ping").json() == {"ok": True}


# ---- /config ------------------------------------------------------------------------


def test_config_endpoint_lists_effective_settings(client, tmp_path):
    body = client.get("/config").json()
    assert body["port"] == 8765 and body["default_model"] == "qwen3.5:4b" and body["think"] is False
    assert body["data_dir"] == str(tmp_path)


# ---- serving the built dashboard -----------------------------------------------------------


def test_root_explains_when_dashboard_is_not_built(client):
    body = client.get("/").json()
    assert body["name"] == "Zayona Agent" and "not built" in body["dashboard"]


@pytest.fixture
def dashboard_client(tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>zayona-dashboard</html>")
    (dist / "assets" / "app.js").write_text("console.log(1)")
    (dist / "favicon.svg").write_text("<svg/>")
    (tmp_path / "secret.txt").write_text("TOP SECRET")
    settings = Settings(
        data_dir=tmp_path / "data", _env_file=None, ollama_url="http://127.0.0.1:1", ollama_timeout_s=0.2, dashboard_dir=dist
    )
    with TestClient(create_app(settings, provider=FakeProvider())) as c:
        yield c


def test_dashboard_is_served_and_api_still_wins(dashboard_client):
    c = dashboard_client
    assert "zayona-dashboard" in c.get("/").text
    assert c.get("/").headers["cache-control"] == "no-cache"
    assert c.get("/assets/app.js").text == "console.log(1)"
    assert c.get("/favicon.svg").text == "<svg/>"
    assert c.get("/health").json()["version"] == "0.1.0"
    assert c.get("/models").json()["default_model"] == "qwen3.5:4b"
    assert c.get("/docs").status_code == 200


def test_dashboard_responses_carry_strict_security_headers(dashboard_client):
    for url in ("/", "/assets/app.js", "/favicon.svg"):
        h = dashboard_client.get(url).headers
        csp = h["content-security-policy"]
        assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp and "connect-src 'self'" in csp
        assert "http" not in csp  # no third-party origins anywhere
        assert h["x-frame-options"] == "DENY" and h["x-content-type-options"] == "nosniff"


def test_unknown_paths_404_as_json_and_cannot_escape_the_dashboard_folder(dashboard_client):
    c = dashboard_client
    assert c.get("/nope").status_code == 404 and c.get("/nope").json() == {"detail": "Not Found"}
    for url in ("/../secret.txt", "/%2e%2e/secret.txt", "/..%2fsecret.txt", "/assets/../../secret.txt"):
        r = c.get(url)
        assert "TOP SECRET" not in r.text, url
    assert c.get("/conversations/does-not-exist").status_code == 404


# ---- CLI ------------------------------------------------------------------------------------


def test_help_shows_bracketed_arguments():
    buf = io.StringIO()
    ChatSession(object(), Console(file=buf, width=100, force_terminal=False, color_system=None)).console.print(
        __import__("zayona.cli_chat", fromlist=["HELP"]).HELP
    )
    out = buf.getvalue()
    assert "/history [n]" in out and "/model [name]" in out


def test_dashboard_command(monkeypatch, tmp_path):
    runner = CliRunner()
    opened = []
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url) or True)
    monkeypatch.setenv("ZAYONA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setenv("ZAYONA_DASHBOARD_DIR", str(tmp_path / "missing"))
    r = runner.invoke(cli_app, ["dashboard"])
    assert r.exit_code == 1 and "has not been built" in r.output and "npm run build" in r.output and not opened

    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("x")
    monkeypatch.setenv("ZAYONA_DASHBOARD_DIR", str(dist))
    monkeypatch.setattr("zayona.cli.start_backend", lambda settings, api: (False, None))  # no real process here
    monkeypatch.setenv("ZAYONA_PORT", "8123")
    r = runner.invoke(cli_app, ["dashboard"])
    assert r.exit_code == 0 and opened == ["http://127.0.0.1:8123/"]
    opened.clear()
    assert runner.invoke(cli_app, ["dashboard", "--no-open"]).exit_code == 0 and not opened
