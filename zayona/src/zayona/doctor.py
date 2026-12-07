"""Environment checks for `zayona doctor`. Works whether or not the backend is running."""

import shutil
import socket
import sqlite3
import subprocess
import sys
from dataclasses import dataclass

import httpx

from .cli_client import ApiClient
from .config import Settings

OK, WARN, FAIL = "ok", "warn", "fail"


@dataclass
class Check:
    status: str
    name: str
    detail: str
    hint: str = ""


def run_checks(settings: Settings, api: ApiClient) -> list[Check]:
    checks: list[Check] = []

    ver = sys.version_info
    version_text = f"{ver.major}.{ver.minor}.{ver.micro}"
    if ver >= (3, 12):
        checks.append(Check(OK, "Python", version_text))
    else:
        checks.append(Check(FAIL, "Python", version_text, "Python 3.12+ is required."))

    try:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        probe = settings.data_dir / ".write-test"
        probe.write_text("x")
        probe.unlink()
        free_gb = shutil.disk_usage(settings.data_dir).free / 1e9
        status = OK if free_gb >= 2 else WARN
        checks.append(Check(status, "Data folder", f"{settings.data_dir} ({free_gb:.0f} GB free)", "Free up disk space." if status == WARN else ""))
    except OSError as e:
        checks.append(Check(FAIL, "Data folder", f"{settings.data_dir}: {e}", "Set ZAYONA_DATA_DIR to a writable folder."))

    # Ollama, checked directly so this works with the backend stopped.
    try:
        resp = httpx.get(f"{settings.ollama_url}/api/tags", timeout=settings.ollama_timeout_s)
        resp.raise_for_status()
        names = [m["name"] for m in resp.json().get("models", [])]
        checks.append(Check(OK, "Ollama", f"reachable, {len(names)} model(s)"))
        if settings.default_model in names:
            checks.append(Check(OK, "Default model", settings.default_model))
        else:
            checks.append(Check(FAIL, "Default model", f"{settings.default_model} is not installed", f"Run: ollama pull {settings.default_model}"))
    except (httpx.HTTPError, ValueError, KeyError) as e:
        checks.append(Check(FAIL, "Ollama", f"not reachable at {settings.ollama_url} ({type(e).__name__})", "Start the Ollama app or run: ollama serve"))

    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,memory.used", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=10, check=True,
        ).stdout.strip().splitlines()[0]
        checks.append(Check(OK, "GPU", out))
    except (OSError, subprocess.SubprocessError, IndexError):
        checks.append(Check(WARN, "GPU", "no NVIDIA GPU visible to nvidia-smi", "Inference would run on the CPU, which is much slower."))

    if api.is_up():
        try:
            h = api.health()
            checks.append(Check(OK, "Backend", f"running, version {h['version']}, port {settings.port}"))
        except Exception as e:  # health must never crash the doctor
            checks.append(Check(WARN, "Backend", f"running but unhealthy: {e}"))
    else:
        in_use = False
        with socket.socket() as s:
            s.settimeout(0.5)
            in_use = s.connect_ex((settings.host, settings.port)) == 0
        if in_use:
            checks.append(Check(FAIL, "Backend", f"port {settings.port} is used by another program", "Set ZAYONA_PORT to a free port."))
        else:
            checks.append(Check(WARN, "Backend", "not running", "Start it with: zayona start"))

    if settings.db_path.exists():
        try:
            con = sqlite3.connect(f"{settings.db_path.as_uri()}?mode=ro", uri=True, timeout=5)
            try:
                result = con.execute("PRAGMA quick_check").fetchone()[0]
            finally:
                con.close()
            checks.append(Check(OK if result == "ok" else FAIL, "Database", f"{settings.db_path.name}: {result}", "" if result == "ok" else "Restore from data/backups."))
        except sqlite3.Error as e:
            checks.append(Check(FAIL, "Database", f"{settings.db_path.name}: {e}", "Restore from data/backups."))
    else:
        checks.append(Check(OK, "Database", "not created yet (made on first start)"))

    # Playwright / browser automation (optional)
    from .browser import INSTALL_HINT, playwright_available
    if playwright_available():
        try:
            r = subprocess.run([sys.executable, "-m", "playwright", "install", "--dry-run", "chromium"], capture_output=True, timeout=10)
            has_chromium = r.returncode == 0 or b"chromium" in (r.stdout + r.stderr).lower()
        except Exception:
            has_chromium = False
        checks.append(Check(OK, "Browser (Playwright)", "installed, Chromium available" if has_chromium else "installed"))
    else:
        checks.append(Check(WARN, "Browser (Playwright)", "not installed (optional)",
                            INSTALL_HINT))

    return checks
