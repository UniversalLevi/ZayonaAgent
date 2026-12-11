"""Run the Zayona backend automatically when you log in to Windows, via Task Scheduler.

Only Windows is supported (Task Scheduler / schtasks.exe); on other platforms these
functions raise AutostartUnsupported so the CLI can report that plainly.

The argument-building functions (`_create_args`, `_delete_args`, `_query_args`) are
pure and OS-independent so they can be unit-tested without a real Windows machine or
a real schtasks.exe; only `enable`/`disable`/`status` check `os.name` and shell out.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

TASK_NAME = "ZayonaAgent"


class AutostartUnsupported(Exception):
    """Raised when autostart is requested on a non-Windows platform."""


def _project_dir() -> Path:
    # src/zayona/autostart.py -> src/zayona -> src -> <project root>
    return Path(__file__).resolve().parents[2]


def _task_command(python_exe: str | None = None, project_dir: Path | None = None) -> str:
    """The single command line Task Scheduler will run at logon.

    Runs `python -m zayona.cli start` from the project folder (via `cmd /c cd /d ...`) so
    it picks up the same .env/data folder as a manually-started backend, and detaches
    immediately since `start` itself backgrounds the real server process.
    """
    py = python_exe or sys.executable
    proj = project_dir or _project_dir()
    # `python -m zayona` is the backend entry point; the CLI lives in zayona.cli.
    # Using the former here would keep this command running as the foreground server
    # and would never execute the `start` subcommand.
    return f'cmd /c cd /d "{proj}" && "{py}" -m zayona.cli start'


def _create_args(python_exe: str | None = None, project_dir: Path | None = None) -> list[str]:
    return [
        "schtasks", "/create", "/tn", TASK_NAME,
        "/tr", _task_command(python_exe, project_dir),
        "/sc", "onlogon", "/rl", "limited", "/f",
        # A short delay avoids racing the rest of Windows' logon startup (Explorer, network,
        # Ollama if it also autostarts); `zayona start` is idempotent either way (see below),
        # this just makes the common case faster and quieter.
        "/delay", "0000:30",
    ]


def _delete_args() -> list[str]:
    return ["schtasks", "/delete", "/tn", TASK_NAME, "/f"]


def _query_args() -> list[str]:
    return ["schtasks", "/query", "/tn", TASK_NAME, "/fo", "list"]


def _require_windows() -> None:
    if os.name != "nt":
        raise AutostartUnsupported(
            "Autostart uses Windows Task Scheduler and is only available on Windows."
        )


def enable(python_exe: str | None = None, project_dir: Path | None = None) -> str:
    """Create (or replace) the logon task. Returns a human-readable confirmation."""
    _require_windows()
    result = subprocess.run(_create_args(python_exe, project_dir), capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"schtasks failed to create the task: {(result.stderr or result.stdout).strip()}")
    return f"Zayona will now start automatically when you log in (task '{TASK_NAME}')."


def disable() -> str:
    """Remove the logon task if present. Returns a human-readable confirmation."""
    _require_windows()
    result = subprocess.run(_delete_args(), capture_output=True, text=True)
    if result.returncode != 0:
        combined = (result.stderr or result.stdout).lower()
        if "cannot find" in combined or "does not exist" in combined:
            return "Autostart was not enabled; nothing to remove."
        raise RuntimeError(f"schtasks failed to remove the task: {(result.stderr or result.stdout).strip()}")
    return "Autostart has been disabled."


def status() -> str:
    """'enabled', 'disabled', or raises AutostartUnsupported off Windows."""
    _require_windows()
    result = subprocess.run(_query_args(), capture_output=True, text=True)
    return "enabled" if result.returncode == 0 else "disabled"
