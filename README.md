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

## Phase 2: database
SQLite at data\zayona.db (WAL mode), migrated automatically at startup with Alembic.
A backup is written to data\backups\ before any pending migration on an existing database.
A corrupt database is never modified; the backend refuses to start and says so in the log.
Endpoints: POST/GET /conversations, GET/PATCH/DELETE /conversations/{id},
POST/GET /conversations/{id}/messages. Interactive docs: http://127.0.0.1:8765/docs

## Phase 3: chat engine
POST /conversations/{id}/chat  -> Server-Sent Events: start, token..., done | error.
Body: {"content": "...", "model"?, "think"?, "temperature"?, "max_tokens"?}
POST /conversations/{id}/cancel, GET /models, POST /models/unload.
One generation at a time (409 if busy). A cancelled, timed-out or interrupted reply keeps the text
generated so far. Thinking mode is OFF by default (ZAYONA_THINK=true to enable) and is never stored.
Settings (ZAYONA_ prefix): MAX_TOKENS, TEMPERATURE, THINK, KEEP_ALIVE, GENERATION_TIMEOUT_S,
GENERATION_IDLE_TIMEOUT_S, SYSTEM_PROMPT, NUM_CTX. OLLAMA_URL must be this machine; cloud URLs are refused.
Context is trimmed oldest-first using a conservative character-based token estimate (no tokenizer offline).
