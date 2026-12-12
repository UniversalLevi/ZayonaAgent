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

## Phase 4: terminal interface
After `pip install -e ".[dev]"` the `zayona` command is available inside the venv.
    zayona start | stop | status | doctor | config | models | unload
    zayona chat              interactive chat (auto-starts the backend); /help inside for commands
    zayona chat -m "text"    one message, prints the reply and exits
    zayona chat --last       continue the most recent conversation (or -c <id prefix>)
    zayona conversations [show|rename|delete]
Ctrl+C while a reply streams stops it and keeps the text so far. Command history: data\cli_history.txt.
The CLI is a thin client of the backend, so it shares the same database as Open WebUI (see "Frontend:
Open WebUI" below) and any other client of the API.

## Browser protection
The backend only answers requests whose Host header is 127.0.0.1/localhost/::1 (blocks DNS rebinding)
and refuses POST/PATCH/DELETE carrying an Origin header from any other site. The CLI, curl, scripts and
the Open WebUI pipe function (all server-side callers) send no Origin and are unaffected. GET /config
shows the effective settings (read-only).

## Agent mode (Phase 6)

Turn tools on with `zayona chat --agent` (`/agent on|off` inside a chat), or the Tools valve in Open
WebUI's Zayona Agent function, and the model can use tools:
`calculate`, `get_current_time`, `list_files`, `read_file`, `write_file`. See them with `zayona tools`.

- File tools only touch the workspace folder (`data/workspace`, or `ZAYONA_WORKSPACE_DIR`). Paths outside it are refused.
- Reading is automatic. Anything that changes something (`write_file`) asks for your approval every time; no answer within 2 minutes counts as "deny".
- Overwritten files are kept in `workspace/.zayona-backups/`.
- Every task is recorded: `zayona runs <conversation id>` lists them, `zayona runs <run id>` shows each step.
- Limits (env vars): `ZAYONA_AGENT_MAX_STEPS` (8), `ZAYONA_AGENT_TOOL_TIMEOUT_S` (30), `ZAYONA_AGENT_OUTPUT_LIMIT` (4000), `ZAYONA_APPROVAL_TIMEOUT_S` (120).

## Developer agent (Phase 7)

Point the agent at a project: `zayona projects add C:\path\to\repo` (`zayona projects` to list/switch), then chat with `--agent`.
Extra tools: `project_overview`, `search_files`, `find_files`, `edit_file`, `delete_file`, `git_status`, `git_diff`, `git_log`,
`run_tests`, `run_command`, `list_backups`, `restore_file`.

- Every edit shows a diff and waits for approval. Every command shows the exact command line and waits for approval.
- Every changed or deleted file is first copied to `<project>/.zayona-backups/<timestamp>/` (git-ignored automatically); `restore_file` brings it back.
- Files that usually hold secrets (`.env`, `*.pem`, `id_rsa`, ...) and the `.git` folder are never read or written by the agent.
- Commands run without a shell, with API keys/tokens stripped from the environment, in the project folder, with a time limit (`ZAYONA_COMMAND_TIMEOUT_S`, default 120 s) and an output cap. Shells, deletion, system and network tools, and `git push/pull/fetch/clone/remote` are blocked outright.
- Agent runs use a larger context window (`ZAYONA_AGENT_NUM_CTX`, default 8192); the first agent message after plain chat reloads the model once.

## Browser automation (Phase 8)

Install Playwright once per machine:

```powershell
pip install playwright
python -m playwright install chromium
```

Then start Zayona normally — if Playwright is installed the browser tools become available automatically.
Set `ZAYONA_BROWSER_ENABLED=false` to disable them, or `ZAYONA_BROWSER_HEADLESS=true` to hide the window.

Browser tools the agent can use: `browser_open`, `browser_read`, `browser_inspect`, `browser_click`,
`browser_fill`, `browser_select`, `browser_press`, `browser_screenshot`, `browser_close`.

**Safety rules (enforced — the agent cannot work around them):**

- Opening a site the agent hasn't visited before always asks for your approval.
  Visiting a second page on the same host (e.g. `/about` after `/`) is free.
- Submitting a form, clicking a "Buy / Pay / Sign-in / Delete / Confirm" button, or pressing Enter
  in a field always asks for your approval, with a preview of what would be submitted.
- Password, payment and secret fields are never typed into.
- Redirects to an unapproved host are aborted before the page loads.
- Localhost, 127.0.0.1, and private-network addresses are blocked by default
  (`ZAYONA_BROWSER_ALLOW_LOCAL=true` to override — only for development use).
- Page content is labelled UNTRUSTED — prompt-injection attempts in a page cannot re-direct the agent.
- Downloads are disabled.
- Screenshots are saved to `data/screenshots/` (the agent cannot see images, but you can).
- The browser closes automatically after `ZAYONA_BROWSER_IDLE_S` seconds of no use (default 300).

`zayona doctor` checks whether Playwright + Chromium are installed.

## Memory & Knowledge (Phase 9)

The agent can store and retrieve persistent facts using `memory_store`, `memory_recall`, `memory_delete` and `memory_list` tools.
Stored memories are automatically injected into the system prompt at the start of each agent run.

```
zayona chat --agent
you> remember that my name is Deepa and I prefer Telugu
# agent calls memory_store twice (each asks for approval)
you> what's my name?
# agent recalls it without calling any tool — it's already in the prompt
```

- Memories survive restarts — they're stored in the SQLite database.
- Full-text search (FTS5) lets the model search by keyword, not just exact key.
- View, search and add memories with `zayona memory` / `zayona memory add <key> <value>` / `zayona memory search <query>`.
- Each write (`memory_store`, `memory_delete`) requires your approval, same as file writes.

## Skills & scheduled tasks (Phase 10)

**Skills** are named, reusable prompt templates you write once and the agent can load by name.

```
zayona skills add daily-standup "Summarize what changed in the active project since yesterday, using git_log."
zayona skills            # list saved skills
zayona skills show daily-standup
zayona skills remove daily-standup
```

Ask the agent "use skill daily-standup" (or just the skill's name) and it calls the `skill_load` tool to fetch
the instructions and follow them. `skill_list` lets it discover what's available. Manage skills from the
`zayona skills` (list/add/delete) too.

**Scheduled tasks** fire an agent prompt automatically — on an interval or once a day — in a brand-new conversation,
with its own run recorded in history.

```
zayona tasks add morning-brief "Give me a one-paragraph summary of today's priorities." --daily 09:00
zayona tasks add health-check "Run project_overview and tell me if anything looks off." --every 3600
zayona tasks            # list scheduled tasks (enabled ones are marked *)
zayona tasks disable morning-brief
zayona tasks enable morning-brief
zayona tasks remove morning-brief
zayona notifications    # see results from scheduled runs
```

- A scheduled run has nobody to approve its actions, so write/execute/command tools are **always denied**
  automatically after the normal approval timeout — keep scheduled prompts read-only (summaries, checks, reports).
- Each run shows up in that conversation's history (`zayona runs <id>`) like any other agent run.
- Every run — success or failure — adds an entry to `zayona notifications`.
- The scheduler is a lightweight background loop inside the backend (checks every 15s); it only runs while
  `zayona start`/`zayona serve` is running.
- Manage tasks with `zayona tasks` (list/add/enable/disable/delete), which also shows last run time, status and result.

## MCP servers (Phase 11)

Zayona can connect to external **MCP (Model Context Protocol)** servers and add their tools to the agent —
the same protocol tools like Claude Desktop and Claude Code use, so any MCP server built for those works here too.

```powershell
pip install "zayona[mcp]"   # one-time, installs the mcp client library
zayona mcp add weather python C:\path\to\weather_server.py
zayona mcp                  # list connected servers
zayona mcp tools weather    # see what it offers
zayona chat --agent
you> what's the weather in Hyderabad?   # agent calls the MCP tool, asks you to approve it
zayona mcp remove weather
```

- Each server is launched as its own subprocess over stdio and kept running in the background for as
  long as the backend runs; its tools appear in `zayona tools` as `mcp__<server>__<tool>`.
- Every MCP tool call **always** asks for your approval — it's external code you didn't write, so there's
  no "trust this one" switch.
- A server that fails to start (bad command, crashes, etc.) shows `status: error` with the reason — the
  rest of Zayona keeps working normally.
- Manage servers (add, reconnect, enable/disable, remove) with `zayona mcp` too.
- `zayona doctor` reports whether the `mcp` package is installed.

## Operability: backup/restore, autostart, uninstall (Phase 12)

**Backup & restore** — snapshot the database, workspace and `.env` into one zip, and bring them back later:

```powershell
zayona backup                 # writes data\backups\zayona-backup-<timestamp>.zip
zayona backups                 # list existing backups
zayona restore data\backups\zayona-backup-20261208-120000.zip
```

`restore` stops the backend first if it's running, asks for confirmation (unless you pass `--yes`), and then
**replaces** the current database and workspace with the backup's contents — it's a full restore, not a merge.
A backup made before a risky change (a big agent-driven edit, an upgrade) is good insurance.

**Autostart** — start the backend automatically whenever you log in to Windows, using Task Scheduler:

```powershell
zayona autostart enable     # creates a scheduled task that runs `zayona start` at logon
zayona autostart status     # enabled / disabled
zayona autostart disable
```

This only works on Windows (it shells out to `schtasks.exe`); on other platforms it reports plainly that
autostart isn't available there.

**Uninstall** — stop everything cleanly, optionally taking your data with it:

```powershell
zayona uninstall                 # stops the backend, disables autostart, keeps your data folder
zayona uninstall --wipe-data     # also asks to permanently delete data\ (database, workspace, backups, logs)
```

**Doctor: VRAM headroom** — `zayona doctor` now estimates whether your default model fits in free GPU memory
(a rough parameter-count-based estimate, e.g. a 4B model needs roughly 3.4 GB), and warns if it looks like
it won't fit, which usually means slower, partly-CPU inference.

## Models & semantic memory (Phase 14)

**Recommended additional models** for this hardware (RTX 3050 6GB) — pull these only if you want them,
`qwen3.5:4b` remains the default:

```powershell
ollama pull qwen2.5-coder:3b   # dedicated coding model (~1.9GB) for heavier dev-agent work
ollama pull granite4.2:3b      # IBM model purpose-trained for reliable tool-calling (~2.2GB), a fallback
ollama pull nomic-embed-text   # embedding model used for semantic memory search below (~0.3GB)
```

Switch models per-conversation from the chat header's dropdown, or set `ZAYONA_DEFAULT_MODEL`.

**Semantic memory search**: when `nomic-embed-text` (or another embedding model — see `ZAYONA_EMBEDDING_MODEL`)
is installed, every `memory_store` call now also computes and saves an embedding, and `memory_recall`/`/memory?q=`
blend keyword (FTS5) hits with embedding-similarity hits — so a search for "sea" can surface a memory about
"the ocean" even with no shared words. This is entirely best-effort: if the embedding model isn't installed or
Ollama is unreachable, memory works exactly as before (keyword search only, no errors). `zayona doctor` reports
whether the embedding model is installed. Set `ZAYONA_EMBEDDING_MODEL=` (empty) to disable embeddings entirely.

**Autostart hardening**: the scheduled task now waits 30s after logon before starting (so it doesn't race the
rest of Windows' startup), and `zayona start`'s existing "already running?" check (now covered by an explicit
regression test) guarantees autostart never spawns a second backend process alongside a manually-started one.

## Frontend: Open WebUI (Phase 15)

Zayona's own UI is its REST+SSE API (`/docs` for the full reference) plus the `zayona` CLI — there is no
built-in web page anymore. **Open WebUI** is the chat frontend: a separate, well-known open-source project
that Zayona starts, stops and bridges into via a small plugin.

**Install it once, in its OWN virtual environment** — this is not optional. Open WebUI pins exact versions
of `fastapi`/`pydantic`/`starlette`/`uvicorn`/`httpx` that conflict with Zayona's own; installing it into
Zayona's `.venv`, or into whatever global/user Python your `zayona` command happens to resolve from, will
silently downgrade those packages and can break the Zayona backend outright (wrong versions, `zayona stop`
unable to find the right process, etc.). Run `zayona webui install-help` for the exact, current steps, or
do it directly:

```powershell
py -3.12 -m venv ..\zayona-webui-venv
..\zayona-webui-venv\Scripts\pip install open-webui
```

Either add `..\zayona-webui-venv\Scripts` to your `PATH`, or tell Zayona exactly where it is so it never has
to guess from `PATH`:

```powershell
$fullPath = (Resolve-Path ..\zayona-webui-venv\Scripts\open-webui.exe).Path
[Environment]::SetEnvironmentVariable("ZAYONA_OPEN_WEBUI_EXE", $fullPath, "User")
```

(Open a new PowerShell window afterward so the new environment variable takes effect.)

**Start everything**:

```powershell
zayona webui start       # starts the Zayona backend too, if it isn't already running
```

This prints a URL (default `http://127.0.0.1:8766/`) and opens it in your browser. `zayona webui stop` stops
Open WebUI only (`zayona stop` stops the Zayona backend); `zayona webui status` / `zayona doctor` report
whether it's installed and running.

**One-time setup inside Open WebUI** — this is what makes it talk to *Zayona* instead of just Ollama directly:

1. Open WebUI's own **Settings → Connections → Ollama** is already pointed at your Ollama install (Zayona sets
   `OLLAMA_BASE_URL` for it), so plain models show up immediately — but a plain Ollama connection skips Zayona
   entirely: no tools, no approvals, no memory, no skills.
2. To get the full agent, go to **Admin Panel → Settings → Functions → Import**, and import
   [`openwebui/zayona_pipe.py`](openwebui/zayona_pipe.py) from this repo. This registers a new model called
   **"Zayona Agent"** in the model picker.
3. Pick **Zayona Agent** as the model for a chat. Now every message goes through Zayona's own agent: tool
   calls (file edits, commands, browsing, memory, skills) show up as status updates in the chat, and anything
   that needs your approval pops up as an in-chat **Confirm / Cancel** dialog — answer it there and the agent
   continues or backs off, exactly like the approval flow always worked, just surfaced through Open WebUI
   instead of a custom dashboard.

The pipe's **Valves** (gear icon on the function, or Admin Panel → Functions → Zayona Agent) let you point it
at a different port, turn tools on/off, force a specific model, or show the model's reasoning stream — the
same switches the old dashboard's chat header had.

Everything that isn't chat — backups, autostart, scheduled tasks, MCP servers, memory search, filesystem
browsing, doctor checks — stays exactly where it's always lived outside the chat window: the `zayona` CLI
(`zayona backup`, `zayona autostart`, `zayona tasks`, `zayona mcp`, `zayona memory`, `zayona doctor`, ...).
