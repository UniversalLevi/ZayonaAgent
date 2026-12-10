"""Tests for Phase 14's /system/* REST endpoints (doctor, backups, autostart)."""

from __future__ import annotations

import subprocess

import pytest
from fastapi.testclient import TestClient

from zayona import autostart as autostart_mod
from zayona.app import create_app
from zayona.config import Settings


def make_settings(tmp_path) -> Settings:
    return Settings(data_dir=tmp_path, _env_file=None, ollama_url="http://127.0.0.1:1", ollama_timeout_s=0.2)


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(make_settings(tmp_path))) as c:
        yield c


# ---- doctor -----------------------------------------------------------------


def test_doctor_endpoint_reports_backend_running_without_self_http_call(client):
    r = client.get("/system/doctor")
    assert r.status_code == 200
    body = r.json()
    assert body["worst"] in {"ok", "warn", "fail"}
    names = {c["name"] for c in body["checks"]}
    assert "Backend" in names and "Python" in names and "Database" in names
    backend_check = next(c for c in body["checks"] if c["name"] == "Backend")
    assert backend_check["status"] == "ok" and "running" in backend_check["detail"]


# ---- backups ------------------------------------------------------------------


def test_backups_list_then_create(client):
    assert client.get("/system/backups").json() == []
    r = client.post("/system/backups")
    assert r.status_code == 201
    created = r.json()
    assert created["name"].startswith("zayona-backup-") and created["size_bytes"] > 0

    listed = client.get("/system/backups").json()
    assert len(listed) == 1 and listed[0]["name"] == created["name"]


# ---- autostart ------------------------------------------------------------------


def test_autostart_status_unsupported_on_non_windows(client, monkeypatch):
    monkeypatch.setattr(autostart_mod.os, "name", "posix")
    body = client.get("/system/autostart").json()
    assert body["supported"] is False and body["status"] is None
    assert "Windows" in body["message"]


def test_autostart_enable_and_disable_on_windows(client, monkeypatch):
    monkeypatch.setattr(autostart_mod.os, "name", "nt")
    monkeypatch.setattr(autostart_mod, "_project_dir", lambda: __import__("pathlib").PurePosixPath("/fake/project"))
    monkeypatch.setattr(
        autostart_mod.subprocess, "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout="SUCCESS", stderr=""),
    )
    r = client.post("/system/autostart/enable")
    assert r.status_code == 200
    body = r.json()
    assert body["supported"] is True and body["status"] == "enabled"

    r = client.post("/system/autostart/disable")
    assert r.status_code == 200
    assert r.json()["status"] == "enabled"  # status() is mocked to always report success (exit 0) here


def test_autostart_enable_failure_returns_500(client, monkeypatch):
    monkeypatch.setattr(autostart_mod.os, "name", "nt")
    monkeypatch.setattr(autostart_mod, "_project_dir", lambda: __import__("pathlib").PurePosixPath("/fake/project"))
    monkeypatch.setattr(
        autostart_mod.subprocess, "run",
        lambda *a, **k: subprocess.CompletedProcess(a, 1, stdout="", stderr="Access is denied."),
    )
    r = client.post("/system/autostart/enable")
    assert r.status_code == 500
    assert "Access is denied" in r.json()["detail"]
