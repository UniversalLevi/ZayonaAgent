"""Start, stop and check Open WebUI, the chat frontend that replaced Zayona's own dashboard.

Open WebUI is a separate Python package (`open-webui`) with its own server, data folder and
process -- it knows nothing about Zayona. Zayona talks to it only as a process to launch and
watch; the actual bridge between the two lives in openwebui/zayona_pipe.py, which the user
installs once from Open WebUI's Admin > Functions screen.

IMPORTANT -- Open WebUI must live in its OWN virtual environment, never Zayona's. Open WebUI
pins exact versions of fastapi/pydantic/starlette/uvicorn/httpx that routinely conflict with
Zayona's own (and will silently downgrade/break Zayona's backend if `pip install open-webui`
is run into the same venv or the same global/user site-packages Zayona's `zayona` command
resolves to). `installed()` below just checks whatever `open-webui` is first on PATH -- it
cannot verify isolation -- so the CLI's own help text and README are explicit about creating
a second venv.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

from .config import Settings


class WebUIError(Exception):
    """A user-facing problem starting/stopping Open WebUI."""


def pid_file(settings: Settings):
    return settings.data_dir / "webui.pid"


def read_pid(settings: Settings) -> int | None:
    try:
        return int(pid_file(settings).read_text().strip())
    except (OSError, ValueError):
        return None


class MisconfiguredExeError(WebUIError):
    """settings.open_webui_exe is set but doesn't point at a real file."""


def _resolve_exe(settings: Settings, *, strict: bool = False) -> str | None:
    """The open-webui executable to launch, never Zayona's own interpreter.

    Prefers settings.open_webui_exe (an explicit path into Open WebUI's own, separate virtual
    environment -- see `zayona webui install-help`) so launching it never depends on PATH order
    or risks accidentally resolving to something installed in Zayona's own .venv. Falls back to
    a PATH lookup of the `open-webui` executable only if no explicit path was configured.

    If ZAYONA_OPEN_WEBUI_EXE IS set but the path doesn't exist (a typo, a venv that was removed
    or never created), that is almost certainly a mistake the user should hear about -- silently
    falling back to whatever happens to be on PATH defeats the whole point of setting it (it can
    land right back on a broken/conflicting global install). With strict=True, raise instead of
    falling back; callers that just want a yes/no (installed()) keep the lenient behaviour.
    """
    if settings.open_webui_exe:
        if Path(settings.open_webui_exe).is_file():
            return str(settings.open_webui_exe)
        if strict:
            raise MisconfiguredExeError(
                f"ZAYONA_OPEN_WEBUI_EXE is set to '{settings.open_webui_exe}', but that file "
                "doesn't exist. Not falling back to PATH, since that could silently relaunch a "
                "broken/global install -- fix the path (or unset ZAYONA_OPEN_WEBUI_EXE to use "
                "PATH lookup instead)."
            )
        return None
    return shutil.which("open-webui")


def installed(settings: Settings | None = None) -> bool:
    if settings is not None:
        return _resolve_exe(settings) is not None
    return shutil.which("open-webui") is not None


@dataclass
class WebUIStatus:
    running: bool
    url: str
    installed: bool
    exe: str | None  # the open-webui executable `start()` would actually launch, if any


def is_up(settings: Settings) -> bool:
    try:
        r = httpx.get(f"http://127.0.0.1:{settings.webui_port}/health", timeout=2.0)
        return r.status_code == 200
    except httpx.HTTPError:
        return False


def status(settings: Settings) -> WebUIStatus:
    try:
        exe = _resolve_exe(settings, strict=True)
    except MisconfiguredExeError:
        exe = None
    return WebUIStatus(
        running=is_up(settings),
        url=f"http://127.0.0.1:{settings.webui_port}",
        installed=installed(settings),
        exe=exe,
    )


def start(settings: Settings, timeout_s: float = 60.0) -> tuple[bool, int | None]:
    """Return (started_now, pid). Raises WebUIError if open-webui isn't installed or won't start."""
    if is_up(settings):
        return False, read_pid(settings)
    exe = _resolve_exe(settings, strict=True)
    if exe is None:
        raise WebUIError(
            "Open WebUI is not installed (or not found). Install it in its OWN virtual "
            "environment -- never Zayona's .venv, which has conflicting pinned versions of "
            "fastapi/pydantic/starlette and WILL be broken by installing open-webui into it. "
            "Run `zayona webui install-help` for exact steps, then either put that venv's "
            "Scripts folder on PATH or set ZAYONA_OPEN_WEBUI_EXE to the full path of its "
            "open-webui.exe."
        )
    settings.webui_dir.mkdir(parents=True, exist_ok=True)
    err_path = settings.data_dir / "webui.stderr.log"
    env = {
        **os.environ,
        "DATA_DIR": str(settings.webui_dir),
        "WEBUI_AUTH": os.environ.get("WEBUI_AUTH", "False"),  # single-user local box: skip the login screen
        # Point Open WebUI's default Ollama connection straight at the same Ollama Zayona uses,
        # so models are visible there too even before the Zayona Agent pipe function is installed.
        "OLLAMA_BASE_URL": settings.ollama_url,
    }
    kwargs: dict = {}
    if os.name == "nt":
        kwargs["creationflags"] = (
            subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        )
    else:
        kwargs["start_new_session"] = True
    with open(err_path, "ab") as err:
        proc = subprocess.Popen(
            [exe, "serve", "--port", str(settings.webui_port)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=err,
            close_fds=True,
            env=env,
            **kwargs,
        )
    pid_file(settings).write_text(str(proc.pid), encoding="ascii")
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if is_up(settings):
            return True, proc.pid
        code = proc.poll()
        if code is not None:
            pid_file(settings).unlink(missing_ok=True)
            raise WebUIError(f"Open WebUI exited during startup (code {code}). See {err_path}.")
        time.sleep(0.5)
    raise WebUIError(f"Open WebUI did not become ready within {timeout_s:g}s. See {err_path}.")


def _kill_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


def _wait_down(settings: Settings, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not is_up(settings):
            return True
        time.sleep(0.25)
    return not is_up(settings)


def stop(settings: Settings) -> str:
    """Return 'not running', 'stopped' or 'forced'."""
    pidf = pid_file(settings)
    if not is_up(settings):
        pidf.unlink(missing_ok=True)
        return "not running"
    pid = read_pid(settings)
    if pid is not None:
        _kill_tree(pid)
        if _wait_down(settings, 10):
            pidf.unlink(missing_ok=True)
            return "stopped"
        if _wait_down(settings, 5):
            pidf.unlink(missing_ok=True)
            return "forced"
    raise WebUIError(
        f"Could not stop Open WebUI on port {settings.webui_port}. Find it with: "
        f"netstat -ano | findstr {settings.webui_port}"
    )
