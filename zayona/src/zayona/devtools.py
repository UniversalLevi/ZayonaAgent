"""Developer tools: search, precise edits, git, running commands and tests, rollback.

Safety model: reading is automatic; everything that changes files or runs a program needs the user's approval each
time, with a diff or the exact command shown first. The deny-list below is defence in depth, not the boundary.
"""

import asyncio
import fnmatch
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from .tools import (
    SKIP_DIRS, Tool, ToolContext, ToolError, backup_file, is_sensitive, make_diff, resolve_in_workspace,
)

MAX_CAPTURE = 400_000  # bytes of process output kept before the process is killed

BLOCKED_PROGRAMS = {
    # shells and launchers: they would let a single approved line run anything
    "cmd", "powershell", "pwsh", "bash", "sh", "zsh", "fish", "wsl", "start", "explorer", "runas", "sudo", "su",
    # destructive or system-level
    "rm", "rmdir", "rd", "del", "erase", "format", "shutdown", "reboot", "mkfs", "dd", "diskpart", "reg", "regedit",
    "taskkill", "kill", "killall", "icacls", "takeown", "net", "netsh", "schtasks", "sc", "chmod", "chown",
    # network tools (Zayona is local-first; the user can run these themselves)
    "curl", "wget", "ssh", "scp", "sftp", "ftp", "telnet", "nc", "ncat",
}
BLOCKED_GIT = {"push", "pull", "fetch", "clone", "remote", "credential", "submodule", "config"}
SECRET_ENV = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL", re.I)


def _kill_tree(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, check=False)
        else:
            import signal

            os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass


async def run_process(argv: list[str], cwd: Path, timeout: float, extra_env: dict | None = None) -> tuple[int | None, str, bool]:
    """Run without a shell. Returns (exit_code, output, timed_out). Killed on timeout, cancel, or runaway output."""
    env = {k: v for k, v in os.environ.items() if k.startswith("GIT_CONFIG") or not SECRET_ENV.search(k)}
    env.update({"GIT_TERMINAL_PROMPT": "0", "PYTHONUNBUFFERED": "1", "CI": "1", **(extra_env or {})})
    kwargs: dict = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=str(cwd), env=env, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, **kwargs,
    )
    chunks: list[bytes] = []
    size = 0

    async def drain() -> None:
        nonlocal size
        assert proc.stdout is not None
        while data := await proc.stdout.read(8192):
            chunks.append(data)
            size += len(data)
            if size > MAX_CAPTURE:
                _kill_tree(proc)
                return

    try:
        await asyncio.wait_for(drain(), timeout)
        await asyncio.wait_for(proc.wait(), 5)
        timed_out = False
    except asyncio.TimeoutError:
        _kill_tree(proc)
        timed_out = True
    except BaseException:  # cancelled by the agent: never leave the process running
        _kill_tree(proc)
        raise
    finally:
        if proc.returncode is None:
            _kill_tree(proc)
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except asyncio.TimeoutError:
                pass
    return proc.returncode, b"".join(chunks).decode("utf-8", "replace"), timed_out


def tail(text: str, limit: int) -> str:
    """Keep the END of long output: that is where errors and test summaries are."""
    return text if len(text) <= limit else f"[... {len(text) - limit} earlier characters omitted ...]\n" + text[-limit:]


def parse_command(command: str) -> list[str]:
    try:
        argv = shlex.split(command, posix=(os.name != "nt"))
    except ValueError as e:
        raise ToolError(f"Could not parse the command: {e}") from None
    if os.name == "nt":
        argv = [a[1:-1] if len(a) > 1 and a[0] == a[-1] and a[0] in "\"'" else a for a in argv]
    if not argv:
        raise ToolError("Empty command.")
    return argv


def check_policy(argv: list[str]) -> None:
    exe = re.split(r"[\\/]", argv[0])[-1].lower()
    exe = re.sub(r"\.(exe|cmd|bat|com|ps1)$", "", exe)
    if exe in BLOCKED_PROGRAMS:
        raise ToolError(
            f"'{exe}' is not allowed (shells, deletion, system and network tools are blocked). "
            "Use the file tools for files, or ask the user to run it themselves."
        )
    if exe == "git" and any(a in BLOCKED_GIT for a in argv[1:3]):
        raise ToolError("git push/pull/fetch/clone/remote/config are blocked: Zayona does not talk to remote servers.")


def _resolve_exe(argv: list[str]) -> list[str]:
    found = shutil.which(argv[0])
    if not found:
        raise ToolError(f"Program '{argv[0]}' was not found on PATH.")
    return [found, *argv[1:]]


def _format_run(code: int | None, out: str, timed_out: bool, timeout: float, ctx: ToolContext, label: str = "") -> str:
    body = tail(out.strip(), ctx.max_output) or "(no output)"
    if timed_out:
        raise ToolError(f"Timed out after {timeout:g}s and was stopped. Output so far:\n{body}")
    return f"{label}exit code {code}\n{body}"


async def _run_command(args: dict, ctx: ToolContext) -> str:
    argv = parse_command(args["command"])
    check_policy(argv)
    timeout = min(float(args.get("timeout_s", ctx.command_timeout)), ctx.command_timeout)
    code, out, timed_out = await run_process(_resolve_exe(argv), ctx.workspace.resolve(), timeout)
    return _format_run(code, out, timed_out, timeout, ctx)


def _venv_python(root: Path) -> str:
    for rel in (".venv/Scripts/python.exe", "venv/Scripts/python.exe", ".venv/bin/python", "venv/bin/python"):
        if (root / rel).is_file():
            return str(root / rel)
    return shutil.which("python") or shutil.which("python3") or sys.executable


def detect_test_command(root: Path) -> list[str] | None:
    if any((root / f).is_file() for f in ("pytest.ini", "tox.ini", "pyproject.toml", "setup.cfg")) or (root / "tests").is_dir():
        return [_venv_python(root), "-m", "pytest", "-q"]
    pkg = root / "package.json"
    if pkg.is_file():
        try:
            if "test" in json.loads(pkg.read_text(encoding="utf-8")).get("scripts", {}):
                return ["npm", "test"]
        except (ValueError, OSError):
            pass
    return None


async def _run_tests(args: dict, ctx: ToolContext) -> str:
    root = ctx.workspace.resolve()
    argv = parse_command(args["command"]) if args.get("command") else detect_test_command(root)
    if argv is None:
        raise ToolError("No test setup detected (no pytest config, tests folder or npm test script). Ask the user for the command.")
    check_policy(argv)
    code, out, timed_out = await run_process(_resolve_exe(argv), root, ctx.command_timeout)
    if timed_out:
        raise ToolError(f"Tests timed out after {ctx.command_timeout:g}s and were stopped. Output so far:\n{tail(out.strip(), ctx.max_output)}")
    verdict = "PASSED" if code == 0 else "NO TESTS WERE COLLECTED (pytest exit code 5)" if code == 5 else f"FAILED (exit code {code})"
    return f"Tests {verdict}\n" + (tail(out.strip(), ctx.max_output) or "(no output)")


# ---- git (read-only) -------------------------------------------------------------------------------


async def _git(ctx: ToolContext, *args: str) -> str:
    try:
        code, out, timed_out = await run_process(
            ["git", "--no-pager", "-c", "core.quotepath=false", *args], ctx.workspace.resolve(), 20,
            extra_env={"GIT_CEILING_DIRECTORIES": str(ctx.workspace.resolve().parent)},  # never climb into a parent repo
        )
    except FileNotFoundError:
        raise ToolError("git is not installed or not on PATH.") from None
    if timed_out:
        raise ToolError("git timed out.")
    if code != 0:
        if "not a git repository" in out.lower():
            raise ToolError("This project is not a git repository.")
        raise ToolError(f"git failed: {out.strip()[:500]}")
    return out


async def _git_status(args: dict, ctx: ToolContext) -> str:
    return (await _git(ctx, "status", "--short", "--branch")).strip() or "(clean)"


async def _git_diff(args: dict, ctx: ToolContext) -> str:
    cmd = ["diff", "--no-color", "--no-ext-diff"]
    if args.get("staged"):
        cmd.append("--staged")
    if args.get("path"):
        cmd += ["--", resolve_in_workspace(ctx, args["path"]).relative_to(ctx.workspace.resolve()).as_posix()]
    out = (await _git(ctx, *cmd)).strip()
    return out if out else "(no changes; untracked files do not appear in a diff, see git_status)"


async def _git_log(args: dict, ctx: ToolContext) -> str:
    n = max(1, min(int(args.get("count", 10)), 30))
    return (await _git(ctx, "log", "--oneline", "--no-color", f"-n{n}")).strip() or "(no commits yet)"


# ---- search & inspection ----------------------------------------------------------------------------


def _walk_files(root: Path, start: Path):
    for dirpath, dirnames, filenames in os.walk(start):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            yield Path(dirpath) / name


def _looks_binary(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            return b"\0" in f.read(1024)
    except OSError:
        return True


async def _search_files(args: dict, ctx: ToolContext) -> str:
    pattern = args["pattern"]
    if not pattern or len(pattern) > 200:
        raise ToolError("pattern must be 1-200 characters.")
    root = ctx.workspace.resolve()
    start = resolve_in_workspace(ctx, args.get("path", "."))
    if args.get("regex"):
        try:
            rx = re.compile(pattern, re.I)
        except re.error as e:
            raise ToolError(f"Invalid regular expression: {e}") from None
    else:
        rx = re.compile(re.escape(pattern), re.I)
    glob = args.get("glob")

    def work() -> str:
        hits: list[str] = []
        scanned = 0
        for f in _walk_files(root, start):
            rel = f.relative_to(root).as_posix()
            if (glob and not fnmatch.fnmatch(rel, glob)) or is_sensitive(f):
                continue
            try:
                if f.stat().st_size > 1_000_000 or _looks_binary(f):
                    continue
                text = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            scanned += 1
            for i, line in enumerate(text.splitlines(), 1):
                if rx.search(line[:500]):
                    hits.append(f"{rel}:{i}: {line.strip()[:200]}")
                    if len(hits) >= 60:
                        return "\n".join(hits) + "\n[stopped at 60 matches; narrow the search]"
        return "\n".join(hits) if hits else f"No matches ({scanned} files searched)."

    return await asyncio.to_thread(work)


async def _find_files(args: dict, ctx: ToolContext) -> str:
    root = ctx.workspace.resolve()
    pattern = args["pattern"]

    def work() -> str:
        found = [r for f in _walk_files(root, root) if fnmatch.fnmatch((r := f.relative_to(root).as_posix()), pattern)]
        if not found:
            return "No files matched."
        more = f"\n[showing 200 of {len(found)}]" if len(found) > 200 else ""
        return "\n".join(found[:200]) + more

    return await asyncio.to_thread(work)


KEY_FILES = ("README.md", "README", "pyproject.toml", "requirements.txt", "package.json", "Cargo.toml", "go.mod", "Makefile", "pytest.ini", ".gitignore")


async def _project_overview(args: dict, ctx: ToolContext) -> str:
    root = ctx.workspace.resolve()

    def tree() -> list[str]:
        lines: list[str] = []
        for entry in sorted(root.iterdir(), key=lambda p: (p.is_file(), p.name.lower())):
            if entry.name in SKIP_DIRS or entry.name.startswith(".zayona"):
                continue
            if entry.is_dir():
                kids = [k for k in sorted(entry.iterdir()) if k.name not in SKIP_DIRS][:8]
                lines.append(f"{entry.name}/  ({', '.join(k.name + ('/' if k.is_dir() else '') for k in kids)}{', ...' if len(kids) == 8 else ''})")
            else:
                lines.append(entry.name)
            if len(lines) >= 50:
                lines.append("...")
                break
        return lines

    out = [f"Project: {root.name}", "Key files: " + (", ".join(f for f in KEY_FILES if (root / f).exists()) or "none")]
    try:
        out.append("Git: " + (await _git(ctx, "status", "--short", "--branch")).strip().replace("\n", "; ")[:300])
    except ToolError as e:
        out.append(f"Git: {e}")
    tc = detect_test_command(root)
    out.append("Tests: " + (" ".join(Path(tc[0]).name if i == 0 else a for i, a in enumerate(tc)) if tc else "no test setup detected"))
    out.append("Top level:\n" + "\n".join(await asyncio.to_thread(tree)))
    return "\n".join(out)


# ---- editing, deleting, restoring -----------------------------------------------------------------------


def _read_text_keep_eol(target: Path) -> tuple[str, bool]:
    raw = target.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ToolError("That file is not UTF-8 text.") from None
    crlf = "\r\n" in text
    return text.replace("\r\n", "\n"), crlf


def _plan_edit(args: dict, ctx: ToolContext) -> tuple[Path, str, str, bool]:
    target = resolve_in_workspace(ctx, args["path"], write=True)
    if is_sensitive(target):
        raise ToolError("That file may contain credentials, so the agent is not allowed to edit it.")
    if not target.is_file():
        raise ToolError(f"File '{args['path']}' does not exist. Use write_file to create it.")
    old, new = args["old_str"].replace("\r\n", "\n"), args["new_str"].replace("\r\n", "\n")
    if not old:
        raise ToolError("old_str must not be empty.")
    text, crlf = _read_text_keep_eol(target)
    n = text.count(old)
    if n == 0:
        raise ToolError("old_str was not found. Read the file again and copy the exact text (whitespace matters).")
    if n > 1:
        raise ToolError(f"old_str matches {n} places. Include more surrounding lines so it matches exactly once.")
    return target, text, text.replace(old, new, 1), crlf


async def _edit_file(args: dict, ctx: ToolContext) -> str:
    target, _before, after, crlf = _plan_edit(args, ctx)
    version = backup_file(ctx, target)
    target.write_bytes((after.replace("\n", "\r\n") if crlf else after).encode("utf-8"))
    return f"Edited {args['path']} (1 replacement). Previous version saved as version {version}."


def _edit_preview(args: dict, ctx: ToolContext) -> str | None:
    try:
        _t, before, after, _c = _plan_edit(args, ctx)
    except ToolError as e:
        return f"(this edit will fail: {e})"
    return make_diff(args["path"], before, after)


async def _delete_file(args: dict, ctx: ToolContext) -> str:
    target = resolve_in_workspace(ctx, args["path"], write=True)
    if not target.is_file():
        raise ToolError(f"'{args['path']}' is not an existing file (folders cannot be deleted).")
    version = backup_file(ctx, target)
    target.unlink()
    return f"Deleted {args['path']}. It can be brought back with restore_file (version {version})."


def _versions(ctx: ToolContext, rel: str | None = None) -> list[tuple[str, str]]:
    base = ctx.workspace.resolve() / ".zayona-backups"
    if not base.is_dir():
        return []
    out = []
    for vdir in sorted((d for d in base.iterdir() if d.is_dir()), reverse=True):
        for f in vdir.rglob("*"):
            if f.is_file() and (rel is None or f.relative_to(vdir).as_posix() == rel):
                out.append((vdir.name, f.relative_to(vdir).as_posix()))
    return out


async def _list_backups(args: dict, ctx: ToolContext) -> str:
    rel = resolve_in_workspace(ctx, args["path"]).relative_to(ctx.workspace.resolve()).as_posix() if args.get("path") else None
    rows = _versions(ctx, rel)[:50]
    return "\n".join(f"{v}  {p}" for v, p in rows) if rows else "No saved versions."


async def _restore_file(args: dict, ctx: ToolContext) -> str:
    target = resolve_in_workspace(ctx, args["path"], write=True)
    rel = target.relative_to(ctx.workspace.resolve()).as_posix()
    options = [v for v, _ in _versions(ctx, rel)]
    if not options:
        raise ToolError(f"No saved versions of '{rel}'.")
    version = args.get("version") or options[0]
    if version not in options:
        raise ToolError(f"No version '{version}' of '{rel}'. Available: {', '.join(options[:10])}.")
    source = ctx.workspace.resolve() / ".zayona-backups" / version / rel
    note = ""
    if target.exists():
        note = f" The replaced content was saved as version {backup_file(ctx, target)}."
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    return f"Restored {rel} to version {version}.{note}"


def _restore_preview(args: dict, ctx: ToolContext) -> str | None:
    try:
        target = resolve_in_workspace(ctx, args["path"], write=True)
        rel = target.relative_to(ctx.workspace.resolve()).as_posix()
        options = [v for v, _ in _versions(ctx, rel)]
        version = args.get("version") or (options[0] if options else None)
        if not version or version not in options:
            return None
        old = (ctx.workspace.resolve() / ".zayona-backups" / version / rel).read_text(encoding="utf-8")
        return make_diff(rel, target.read_text(encoding="utf-8") if target.is_file() else None, old)
    except (ToolError, OSError, UnicodeDecodeError):
        return None


def dev_tools() -> list[Tool]:
    def obj(props: dict, required: list[str] | None = None) -> dict:
        return {"type": "object", "properties": props, "required": required or []}

    path = {"type": "string", "description": "Path relative to the project."}
    return [
        Tool("project_overview", "Summarise the active project: key files, git state, test setup, top-level layout.", obj({}), "read", _project_overview),
        Tool(
            "search_files", "Search text inside project files. Literal by default, case-insensitive.",
            obj({"pattern": {"type": "string"}, "path": path, "glob": {"type": "string", "description": "Filter, e.g. *.py"}, "regex": {"type": "boolean"}}, ["pattern"]),
            "read", _search_files,
        ),
        Tool("find_files", "Find files by name pattern, e.g. *.py or tests/*.", obj({"pattern": {"type": "string"}}, ["pattern"]), "read", _find_files),
        Tool("git_status", "Show git branch and changed files.", obj({}), "read", _git_status),
        Tool(
            "git_diff", "Show uncommitted changes as a diff.",
            obj({"path": path, "staged": {"type": "boolean"}}), "read", _git_diff,
        ),
        Tool("git_log", "Show recent commits.", obj({"count": {"type": "integer"}}), "read", _git_log),
        Tool(
            "edit_file", "Replace one exact piece of text in a file. Read the file first. Needs approval; a diff is shown.",
            obj({"path": path, "old_str": {"type": "string", "description": "Exact text to replace; must occur once."}, "new_str": {"type": "string"}}, ["path", "old_str", "new_str"]),
            "write", _edit_file, describe=lambda a: f"Edit {a.get('path')}", preview=_edit_preview,
        ),
        Tool(
            "delete_file", "Delete a file (a copy is kept so it can be restored). Needs approval.", obj({"path": path}, ["path"]),
            "write", _delete_file, describe=lambda a: f"Delete {a.get('path')}",
        ),
        Tool("list_backups", "List saved earlier versions of files changed by the agent.", obj({"path": path}), "read", _list_backups),
        Tool(
            "restore_file", "Restore a file to an earlier saved version (default: the latest). Needs approval.",
            obj({"path": path, "version": {"type": "string"}}, ["path"]),
            "write", _restore_file, describe=lambda a: f"Restore {a.get('path')} to {a.get('version') or 'its latest saved version'}", preview=_restore_preview,
        ),
        Tool(
            "run_tests", "Run the project's tests (auto-detects pytest or npm test) and report pass/fail with output. Needs approval.",
            obj({"command": {"type": "string", "description": "Optional custom test command."}}),
            "execute", _run_tests, describe=lambda a: f"Run tests: {a.get('command') or '(auto-detected command)'}", long_running=True,
        ),
        Tool(
            "run_command", "Run a program in the project folder (no shell). Needs approval. Shells, deletion and network tools are blocked.",
            obj({"command": {"type": "string", "description": "e.g. python -m pytest -q"}, "timeout_s": {"type": "integer"}}, ["command"]),
            "execute", _run_command, describe=lambda a: f"Run command: {a.get('command')}", long_running=True,
        ),
    ]
