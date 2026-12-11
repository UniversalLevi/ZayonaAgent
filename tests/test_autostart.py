import subprocess
from pathlib import Path

import pytest

from zayona import autostart


def test_task_command_uses_cd_and_python_executable():
    cmd = autostart._task_command(python_exe=r"C:\venv\Scripts\python.exe", project_dir=Path(r"C:\zayona"))
    assert cmd == 'cmd /c cd /d "C:\\zayona" && "C:\\venv\\Scripts\\python.exe" -m zayona.cli start'


def test_create_args_shape():
    args = autostart._create_args(python_exe="python.exe", project_dir=Path("C:/zayona"))
    assert args[:4] == ["schtasks", "/create", "/tn", autostart.TASK_NAME]
    assert "/tr" in args
    assert "/f" in args  # always replace without prompting
    assert "/delay" in args  # avoids racing the rest of Windows' logon startup


def test_delete_and_query_args_reference_task_name():
    assert autostart._delete_args() == ["schtasks", "/delete", "/tn", autostart.TASK_NAME, "/f"]
    assert autostart._query_args()[:4] == ["schtasks", "/query", "/tn", autostart.TASK_NAME]


def test_enable_disable_status_refuse_on_non_windows(monkeypatch):
    monkeypatch.setattr(autostart.os, "name", "posix")
    with pytest.raises(autostart.AutostartUnsupported):
        autostart.enable()
    with pytest.raises(autostart.AutostartUnsupported):
        autostart.disable()
    with pytest.raises(autostart.AutostartUnsupported):
        autostart.status()


def test_enable_calls_schtasks_create_and_succeeds(monkeypatch):
    monkeypatch.setattr(autostart.os, "name", "nt")
    seen = {}

    def fake_run(args, capture_output, text):
        seen["args"] = args
        return subprocess.CompletedProcess(args, 0, stdout="SUCCESS", stderr="")

    monkeypatch.setattr(autostart.subprocess, "run", fake_run)
    msg = autostart.enable(python_exe="python.exe", project_dir=Path("C:/zayona"))
    assert seen["args"][:2] == ["schtasks", "/create"]
    assert "automatically" in msg


def test_enable_raises_on_schtasks_failure(monkeypatch):
    monkeypatch.setattr(autostart.os, "name", "nt")
    monkeypatch.setattr(
        autostart.subprocess, "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 1, stdout="", stderr="Access is denied."),
    )
    with pytest.raises(RuntimeError, match="Access is denied"):
        autostart.enable(python_exe="python.exe", project_dir=Path("C:/zayona"))


def test_disable_reports_nothing_to_remove_when_task_missing(monkeypatch):
    monkeypatch.setattr(autostart.os, "name", "nt")
    monkeypatch.setattr(
        autostart.subprocess, "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 1, stdout="", stderr="ERROR: The system cannot find the file specified."),
    )
    assert "nothing to remove" in autostart.disable().lower()


def test_disable_succeeds(monkeypatch):
    monkeypatch.setattr(autostart.os, "name", "nt")
    monkeypatch.setattr(
        autostart.subprocess, "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout="SUCCESS", stderr=""),
    )
    assert "disabled" in autostart.disable().lower()


def test_status_enabled_and_disabled(monkeypatch):
    monkeypatch.setattr(autostart.os, "name", "nt")
    monkeypatch.setattr(autostart.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0))
    assert autostart.status() == "enabled"
    monkeypatch.setattr(autostart.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1))
    assert autostart.status() == "disabled"
