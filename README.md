# Zayona Agent (Phase 1: backend foundation)

Local-first personal AI workstation. See MASTER_PLAN.md for the full blueprint.

## Setup (PowerShell, from this folder)
    python -m venv .venv
    .\.venv\Scripts\Activate.ps1
    pip install -e ".[dev]"
    pytest

## Run
    .\scripts\start.ps1     # starts backend on 127.0.0.1:8765, prints health
    .\scripts\stop.ps1
    Invoke-RestMethod http://127.0.0.1:8765/health

## Configuration
Env vars with the ZAYONA_ prefix (or a .env file): HOST (loopback only), PORT, OLLAMA_URL,
OLLAMA_TIMEOUT_S, DEFAULT_MODEL, NUM_CTX, DATA_DIR, LOG_LEVEL.
Logs: data\logs\zayona.log.

## Status
Phase 1 verified on Linux/Python 3.13 only; Windows verification pending.
