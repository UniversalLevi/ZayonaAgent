"""Unit tests for the Open WebUI process manager (src/zayona/webui.py).

These don't launch a real Open WebUI (it's a separate, optional pip package and brings up a
full web server); instead they exercise the pure logic -- pidfile handling, the "not installed"
error, and start/stop bookkeeping -- the same way tests/test_autostart.py tests schtasks.exe
arg-building without a real Windows scheduler.
"""

import httpx
import pytest

from zayona.config import Settings
from zayona import webui


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(data_dir=tmp_path / "data", _env_file=None, webui_port=18099)


def test_is_up_false_when_nothing_listens(settings):
    assert webui.is_up(settings) is False


def test_status_reports_installed_and_running(settings, monkeypatch):
    monkeypatch.setattr(webui, "installed", lambda s=None: False)
    st = webui.status(settings)
    assert st.installed is False and st.running is False
    assert st.url == f"http://127.0.0.1:{settings.webui_port}"


def test_start_raises_a_clear_error_when_not_installed(settings, monkeypatch):
    monkeypatch.setattr(webui, "_resolve_exe", lambda s, strict=False: None)
    with pytest.raises(webui.WebUIError, match="OWN virtual"):
        webui.start(settings)


def test_resolve_exe_prefers_explicit_path_over_path_lookup(tmp_path, monkeypatch):
    exe = tmp_path / "fake-open-webui.exe"
    exe.write_text("")
    settings = Settings(data_dir=tmp_path / "data", _env_file=None, open_webui_exe=exe)
    monkeypatch.setattr(webui.shutil, "which", lambda name: "/usr/bin/should-not-be-used")
    assert webui._resolve_exe(settings) == str(exe)


def test_resolve_exe_rejects_a_configured_path_that_does_not_exist(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", _env_file=None, open_webui_exe=tmp_path / "missing.exe")
    assert webui._resolve_exe(settings) is None


def test_resolve_exe_falls_back_to_path_lookup_when_unconfigured(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path / "data", _env_file=None)
    monkeypatch.setattr(webui.shutil, "which", lambda name: "/usr/bin/open-webui" if name == "open-webui" else None)
    assert webui._resolve_exe(settings) == "/usr/bin/open-webui"


def test_installed_with_settings_checks_resolve_exe(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path / "data", _env_file=None)
    monkeypatch.setattr(webui, "_resolve_exe", lambda s, strict=False: "/usr/bin/open-webui")
    assert webui.installed(settings) is True
    monkeypatch.setattr(webui, "_resolve_exe", lambda s, strict=False: None)
    assert webui.installed(settings) is False


def test_resolve_exe_strict_raises_on_a_misconfigured_path(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", _env_file=None, open_webui_exe=tmp_path / "missing.exe")
    with pytest.raises(webui.MisconfiguredExeError, match="doesn't exist"):
        webui._resolve_exe(settings, strict=True)


def test_resolve_exe_strict_does_not_fall_back_to_path_on_misconfiguration(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path / "data", _env_file=None, open_webui_exe=tmp_path / "missing.exe")
    monkeypatch.setattr(webui.shutil, "which", lambda name: "/usr/bin/open-webui")
    with pytest.raises(webui.MisconfiguredExeError):
        webui._resolve_exe(settings, strict=True)


def test_status_reports_the_exe_that_would_be_launched(tmp_path):
    exe = tmp_path / "fake-open-webui.exe"
    exe.write_text("")
    settings = Settings(data_dir=tmp_path / "data", _env_file=None, webui_port=18098, open_webui_exe=exe)
    st = webui.status(settings)
    assert st.exe == str(exe)


def test_status_exe_is_none_when_misconfigured(tmp_path):
    settings = Settings(
        data_dir=tmp_path / "data", _env_file=None, webui_port=18097, open_webui_exe=tmp_path / "missing.exe"
    )
    st = webui.status(settings)
    assert st.exe is None
    assert st.installed is False


def test_installed_without_settings_falls_back_to_bare_path_lookup(monkeypatch):
    monkeypatch.setattr(webui.shutil, "which", lambda name: "/usr/bin/open-webui")
    assert webui.installed() is True


def test_start_is_a_noop_when_already_up(settings, monkeypatch):
    monkeypatch.setattr(webui, "is_up", lambda s: True)
    monkeypatch.setattr(webui, "read_pid", lambda s: 999)
    started, pid = webui.start(settings)
    assert started is False and pid == 999


def test_stop_reports_not_running_and_cleans_stale_pidfile(settings):
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    webui.pid_file(settings).write_text("12345", encoding="ascii")
    assert webui.stop(settings) == "not running"
    assert not webui.pid_file(settings).exists()


def test_pid_file_round_trips(settings):
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    assert webui.read_pid(settings) is None
    webui.pid_file(settings).write_text("777", encoding="ascii")
    assert webui.read_pid(settings) == 777


def test_webui_dir_defaults_under_data_dir(settings):
    assert settings.webui_dir == settings.data_dir / "webui"


def test_webui_dir_can_be_overridden(tmp_path):
    custom = tmp_path / "somewhere-else"
    s = Settings(data_dir=tmp_path / "data", _env_file=None, webui_data_dir=custom)
    assert s.webui_dir == custom


def test_is_up_true_when_health_endpoint_answers(settings, monkeypatch):
    class FakeResponse:
        status_code = 200

    class FakeClient:
        def get(self, url, timeout):
            assert url == f"http://127.0.0.1:{settings.webui_port}/health"
            return FakeResponse()

    monkeypatch.setattr(httpx, "get", FakeClient().get)
    assert webui.is_up(settings) is True
