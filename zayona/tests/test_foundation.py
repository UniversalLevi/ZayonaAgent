import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from zayona.app import create_app
from zayona.config import Settings
from zayona.ollama_health import check_ollama


def make_settings(tmp_path, **kw) -> Settings:
    return Settings(data_dir=tmp_path, _env_file=None, **kw)


def test_host_must_be_local(tmp_path):
    with pytest.raises(ValidationError):
        make_settings(tmp_path, host="0.0.0.0")


def test_default_host_is_loopback(tmp_path):
    assert make_settings(tmp_path).host == "127.0.0.1"


def test_invalid_port_and_log_level(tmp_path):
    with pytest.raises(ValidationError):
        make_settings(tmp_path, port=80)
    with pytest.raises(ValidationError):
        make_settings(tmp_path, log_level="LOUD")


def test_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv("ZAYONA_PORT", "9000")
    assert make_settings(tmp_path).port == 9000


async def test_unreachable_ollama_reports_unavailable():
    # Real network: Windows may report refused OR timed out for a dead port, so assert the contract only.
    status = await check_ollama("http://127.0.0.1:1", 1.0)
    assert not status.available
    assert "Ollama" in status.error


async def test_connect_error_message_is_clear(monkeypatch):
    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    transport = httpx.MockTransport(handler)
    real = httpx.AsyncClient
    monkeypatch.setattr(
        "zayona.ollama_health.httpx.AsyncClient",
        lambda **kw: real(transport=transport, **kw),
    )
    status = await check_ollama("http://test", 1.0)
    assert not status.available
    assert "Cannot connect" in status.error and "ollama serve" in status.error


async def test_timeout_message_is_clear(monkeypatch):
    def handler(request):
        raise httpx.ConnectTimeout("slow", request=request)

    transport = httpx.MockTransport(handler)
    real = httpx.AsyncClient
    monkeypatch.setattr(
        "zayona.ollama_health.httpx.AsyncClient",
        lambda **kw: real(transport=transport, **kw),
    )
    status = await check_ollama("http://test", 1.0)
    assert not status.available
    assert "did not respond" in status.error and "ollama serve" in status.error


async def test_ollama_ok_and_bad_json(monkeypatch):
    def handler(request):
        return httpx.Response(200, json={"models": [{"name": "qwen3.5:4b"}]})

    transport = httpx.MockTransport(handler)
    real = httpx.AsyncClient
    monkeypatch.setattr(
        "zayona.ollama_health.httpx.AsyncClient",
        lambda **kw: real(transport=transport, **kw),
    )
    status = await check_ollama("http://test", 1.0)
    assert status.available and status.models == ["qwen3.5:4b"]

    transport = httpx.MockTransport(lambda r: httpx.Response(200, content=b"not json"))
    status = await check_ollama("http://test", 1.0)
    assert not status.available and "JSON" in status.error


def test_health_endpoint_degraded_when_ollama_down(tmp_path):
    settings = make_settings(tmp_path, ollama_url="http://127.0.0.1:1", ollama_timeout_s=1)
    with TestClient(create_app(settings)) as client:
        body = client.get("/health").json()
    assert body["status"] == "degraded"
    assert body["ollama"]["available"] is False
    assert body["ollama"]["error"]


def test_log_file_created(tmp_path):
    settings = make_settings(tmp_path, ollama_url="http://127.0.0.1:1", ollama_timeout_s=1)
    with TestClient(create_app(settings)):
        pass
    assert (tmp_path / "logs" / "zayona.log").exists()


def test_shutdown_requires_token_and_signals_server(tmp_path):
    settings = make_settings(tmp_path, ollama_url="http://127.0.0.1:1", ollama_timeout_s=1)

    class FakeServer:
        should_exit = False

    app = create_app(settings)
    with TestClient(app) as client:
        app.state.server = FakeServer()
        assert client.post("/admin/shutdown").status_code == 403
        assert client.post("/admin/shutdown", headers={"X-Zayona-Token": "wrong"}).status_code == 403
        assert not app.state.server.should_exit
        token = (tmp_path / "zayona.token").read_text()
        assert client.post("/admin/shutdown", headers={"X-Zayona-Token": token}).status_code == 200
        assert app.state.server.should_exit
    assert not (tmp_path / "zayona.token").exists()  # removed on shutdown


def test_shutdown_unavailable_without_launcher(tmp_path):
    settings = make_settings(tmp_path, ollama_url="http://127.0.0.1:1", ollama_timeout_s=1)
    with TestClient(create_app(settings)) as client:
        token = (tmp_path / "zayona.token").read_text()
        assert client.post("/admin/shutdown", headers={"X-Zayona-Token": token}).status_code == 503
