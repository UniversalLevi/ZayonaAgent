"""Environment checks for `zayona doctor`. Works whether or not the backend is running."""

import re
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


def parse_gpu_csv_line(line: str) -> tuple[str, float, float]:
    """'name, total_mib, used_mib' (csv,noheader,nounits) -> (name, total_gb, used_gb)."""
    name, total_mib, used_mib = (p.strip() for p in line.split(","))
    return name, float(total_mib) / 1024, float(used_mib) / 1024


def _format_gpu_line(line: str) -> str:
    name, total_gb, used_gb = parse_gpu_csv_line(line)
    return f"{name}, {total_gb:.1f} GB total, {used_gb:.1f} GB used"


def estimate_model_vram_gb(model_name: str) -> float | None:
    """Rough VRAM needed for an Ollama model tag, from its parameter count (e.g. 'qwen3.5:4b' -> ~3.4 GB).

    Assumes a 4-bit quantization (~0.6 GB per billion parameters) plus ~1 GB of
    overhead for context/KV cache. This is intentionally approximate -- it's a
    sanity check, not a promise -- and returns None when no size can be parsed
    from the tag (e.g. a model named without a parameter count).
    """
    m = re.search(r"(\d+(?:\.\d+)?)\s*[bB](?![a-zA-Z])", model_name)
    if not m:
        return None
    billions = float(m.group(1))
    return round(billions * 0.6 + 1.0, 1)


def estimate_vram_check(gpu_csv_line: str, model_name: str) -> Check:
    """OK/WARN check comparing a model's estimated VRAM need against free GPU memory."""
    needed = estimate_model_vram_gb(model_name)
    if needed is None:
        return Check(OK, "VRAM headroom", f"could not estimate size of '{model_name}' from its name")
    _, total_gb, used_gb = parse_gpu_csv_line(gpu_csv_line)
    free_gb = total_gb - used_gb
    detail = f"{model_name} needs roughly {needed:.1f} GB; {free_gb:.1f} GB free of {total_gb:.1f} GB"
    if free_gb >= needed:
        return Check(OK, "VRAM headroom", detail)
    return Check(
        WARN, "VRAM headroom", detail,
        "The model may not fit entirely in VRAM and could run partly on the CPU (slower). "
        "Try a smaller or more quantized model, or close other GPU programs.",
    )


def _check_python() -> Check:
    ver = sys.version_info
    version_text = f"{ver.major}.{ver.minor}.{ver.micro}"
    if ver >= (3, 12):
        return Check(OK, "Python", version_text)
    return Check(FAIL, "Python", version_text, "Python 3.12+ is required.")


def _check_data_folder(settings: Settings) -> Check:
    try:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        probe = settings.data_dir / ".write-test"
        probe.write_text("x")
        probe.unlink()
        free_gb = shutil.disk_usage(settings.data_dir).free / 1e9
        status = OK if free_gb >= 2 else WARN
        return Check(status, "Data folder", f"{settings.data_dir} ({free_gb:.0f} GB free)", "Free up disk space." if status == WARN else "")
    except OSError as e:
        return Check(FAIL, "Data folder", f"{settings.data_dir}: {e}", "Set ZAYONA_DATA_DIR to a writable folder.")


def _check_ollama(settings: Settings) -> list[Check]:
    # Checked directly (not via the backend) so this works with the backend stopped.
    checks: list[Check] = []
    try:
        resp = httpx.get(f"{settings.ollama_url}/api/tags", timeout=settings.ollama_timeout_s)
        resp.raise_for_status()
        names = [m["name"] for m in resp.json().get("models", [])]
        checks.append(Check(OK, "Ollama", f"reachable, {len(names)} model(s)"))
        def installed(requested: str) -> bool:
            # Ollama returns an explicit `:latest` tag from /api/tags even when
            # the user configured the conventional untagged model name.
            return any(name == requested or name.startswith(requested + ":") for name in names)

        if installed(settings.default_model):
            checks.append(Check(OK, "Default model", settings.default_model))
        else:
            checks.append(Check(FAIL, "Default model", f"{settings.default_model} is not installed", f"Run: ollama pull {settings.default_model}"))
        if settings.embedding_model:
            if installed(settings.embedding_model):
                checks.append(Check(OK, "Embedding model", settings.embedding_model))
            else:
                checks.append(Check(
                    WARN, "Embedding model", f"{settings.embedding_model} is not installed",
                    f"Semantic memory search is disabled until you run: ollama pull {settings.embedding_model} "
                    "(keyword search still works without it).",
                ))
    except (httpx.HTTPError, ValueError, KeyError) as e:
        checks.append(Check(FAIL, "Ollama", f"not reachable at {settings.ollama_url} ({type(e).__name__})", "Start the Ollama app or run: ollama serve"))
    return checks


def _check_gpu(settings: Settings) -> list[Check]:
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10, check=True,
        ).stdout.strip().splitlines()[0]
        return [Check(OK, "GPU", _format_gpu_line(out)), estimate_vram_check(out, settings.default_model)]
    except (OSError, subprocess.SubprocessError, IndexError):
        return [Check(WARN, "GPU", "no NVIDIA GPU visible to nvidia-smi", "Inference would run on the CPU, which is much slower.")]


def _check_backend(settings: Settings, api: ApiClient) -> Check:
    if api.is_up():
        try:
            h = api.health()
            return Check(OK, "Backend", f"running, version {h['version']}, port {settings.port}")
        except Exception as e:  # health must never crash the doctor
            return Check(WARN, "Backend", f"running but unhealthy: {e}")
    in_use = False
    with socket.socket() as s:
        s.settimeout(0.5)
        in_use = s.connect_ex((settings.host, settings.port)) == 0
    if in_use:
        return Check(FAIL, "Backend", f"port {settings.port} is used by another program", "Set ZAYONA_PORT to a free port.")
    return Check(WARN, "Backend", "not running", "Start it with: zayona start")


def _check_database(settings: Settings) -> Check:
    if not settings.db_path.exists():
        return Check(OK, "Database", "not created yet (made on first start)")
    try:
        con = sqlite3.connect(f"{settings.db_path.as_uri()}?mode=ro", uri=True, timeout=5)
        try:
            result = con.execute("PRAGMA quick_check").fetchone()[0]
        finally:
            con.close()
        return Check(OK if result == "ok" else FAIL, "Database", f"{settings.db_path.name}: {result}", "" if result == "ok" else "Restore from data/backups.")
    except sqlite3.Error as e:
        return Check(FAIL, "Database", f"{settings.db_path.name}: {e}", "Restore from data/backups.")


def _check_browser() -> Check:
    from .browser import INSTALL_HINT, playwright_available
    if not playwright_available():
        return Check(WARN, "Browser (Playwright)", "not installed (optional)", INSTALL_HINT)
    try:
        r = subprocess.run([sys.executable, "-m", "playwright", "install", "--dry-run", "chromium"], capture_output=True, timeout=10)
        has_chromium = r.returncode == 0 or b"chromium" in (r.stdout + r.stderr).lower()
    except Exception:
        has_chromium = False
    return Check(OK, "Browser (Playwright)", "installed, Chromium available" if has_chromium else "installed")


def _check_mcp() -> Check:
    from .mcpclient import mcp_available
    if mcp_available():
        return Check(OK, "MCP client", "installed")
    return Check(WARN, "MCP client", "not installed (optional)",
                 "pip install \"zayona[mcp]\" to connect external MCP servers (zayona mcp add ...).")


def _check_webui(settings: Settings) -> Check:
    from . import webui as webui_mod
    if not webui_mod.installed(settings):
        return Check(WARN, "Open WebUI", "not installed",
                     "Run: zayona webui install-help (it must go in its own venv, never Zayona's)")
    if webui_mod.is_up(settings):
        return Check(OK, "Open WebUI", f"running at http://127.0.0.1:{settings.webui_port}")
    return Check(WARN, "Open WebUI", "installed but not running", "zayona webui start")


def run_checks(settings: Settings, api: ApiClient) -> list[Check]:
    """Full check list for the `zayona doctor` CLI command: works whether or not the backend is running."""
    return [
        _check_python(),
        _check_data_folder(settings),
        *_check_ollama(settings),
        *_check_gpu(settings),
        _check_backend(settings, api),
        _check_database(settings),
        _check_browser(),
        _check_mcp(),
        _check_webui(settings),
    ]


def run_checks_in_process(settings: Settings) -> list[Check]:
    """Same checks, for use from inside the already-running backend (e.g. a REST endpoint).

    Skips the ApiClient-based backend check (which would make a blocking HTTP call to
    this very process) in favor of a trivial "running" check, since answering this at
    all proves the backend is up.
    """
    return [
        _check_python(),
        _check_data_folder(settings),
        *_check_ollama(settings),
        *_check_gpu(settings),
        Check(OK, "Backend", f"running, port {settings.port}"),
        _check_database(settings),
        _check_browser(),
        _check_mcp(),
        _check_webui(settings),
    ]
