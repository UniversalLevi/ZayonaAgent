"""Start and stop the background backend. Shares data/zayona.pid and data/zayona.token with scripts/*.ps1."""

import logging
import os
import signal
import subprocess
import sys
import time

from .cli_client import ApiClient, CliError
from .config import Settings

log = logging.getLogger("zayona.process")


def pid_file(settings: Settings):
    return settings.data_dir / "zayona.pid"


def read_pid(settings: Settings) -> int | None:
    try:
        return int(pid_file(settings).read_text().strip())
    except (OSError, ValueError):
        return None


def start_backend(settings: Settings, api: ApiClient, timeout_s: float = 25.0) -> tuple[bool, int | None]:
    """Return (started_now, pid). Raises CliError with log locations if startup fails."""
    if api.is_up():
        return False, read_pid(settings)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    err_path = settings.data_dir / "zayona.stderr.log"
    kwargs: dict = {}
    if os.name == "nt":
        kwargs["creationflags"] = (
            subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        )
    else:
        kwargs["start_new_session"] = True
    with open(err_path, "ab") as err:
        proc = subprocess.Popen(
            [sys.executable, "-m", "zayona"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=err,
            close_fds=True,
            **kwargs,
        )
    pid_file(settings).write_text(str(proc.pid), encoding="ascii")
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if api.is_up():
            return True, proc.pid
        code = proc.poll()
        if code is not None:
            pid_file(settings).unlink(missing_ok=True)
            raise CliError(
                f"The backend exited during startup (code {code}). See {err_path} and "
                f"{settings.log_dir / 'zayona.log'}."
            )
        time.sleep(0.25)
    raise CliError(f"The backend did not become ready within {timeout_s:g}s. See {err_path}.")


def _wait_down(api: ApiClient, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not api.is_up():
            return True
        time.sleep(0.25)
    return not api.is_up()


def _kill_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


def stop_backend(settings: Settings, api: ApiClient) -> str:
    """Return 'not running', 'graceful' or 'forced'."""
    pidf = pid_file(settings)
    if not api.is_up():
        pidf.unlink(missing_ok=True)
        return "not running"
    token_file = settings.data_dir / "zayona.token"
    if token_file.exists():
        try:
            api.shutdown(token_file.read_text(encoding="ascii").strip())
        except CliError as e:
            log.warning("Graceful shutdown request failed: %s", e)
        if _wait_down(api, 10):
            pidf.unlink(missing_ok=True)
            return "graceful"
    pid = read_pid(settings)
    if pid is not None:
        _kill_tree(pid)
        if _wait_down(api, 5):
            pidf.unlink(missing_ok=True)
            return "forced"
    raise CliError(
        f"Could not stop the backend on port {settings.port}. It may have been started from a different "
        f"folder. Find it with: netstat -ano | findstr {settings.port}"
    )
