"""Tool definitions, registry, argument validation and the built-in tools.

Every tool declares a permission category. Anything other than 'read' needs the user's approval
each time it runs; there is deliberately no 'always allow' switch.
"""

import ast
import operator
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

CATEGORIES = ("read", "write", "execute", "browser", "external")


class ToolError(Exception):
    """A tool failed in an expected way; the message is shown to the model so it can recover."""


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict  # JSON-schema object: {"type":"object","properties":{...},"required":[...]}
    category: str
    handler: Callable[[dict, "ToolContext"], Awaitable[str]]
    describe: Callable[[dict], str] | None = None  # human-readable summary for approval prompts
    preview: Callable[[dict, "ToolContext"], str | None] | None = None  # e.g. a diff shown before approval
    long_running: bool = False  # uses the (longer) command timeout instead of the normal tool timeout
    # Dynamic approval: returns {"summary":..., "preview":...} when THIS call needs approval, None when it does not.
    gate: Callable[[dict, "ToolContext"], Awaitable[dict | None]] | None = None

    @property
    def requires_approval(self) -> bool:
        """Always asks (no gate). Browser tools without a gate are safe once a page is open (reading, filling text)."""
        return self.category in ("write", "execute", "external")

    @property
    def asks(self) -> str:
        return "sometimes" if self.gate else "always" if self.requires_approval else "never"

    def schema(self) -> dict:  # the shape Ollama / OpenAI-style providers expect
        return {"type": "function", "function": {"name": self.name, "description": self.description, "parameters": self.parameters}}

    def public(self) -> dict:
        return {
            "name": self.name, "description": self.description, "parameters": self.parameters,
            "category": self.category, "requires_approval": self.requires_approval, "asks": self.asks,
        }


@dataclass
class ToolContext:
    workspace: Path
    max_output: int = 4000
    command_timeout: float = 120.0
    browser: object | None = None  # BrowserManager, when browser automation is available
    memory: object | None = None  # MemoryStore, always available when DB is ready
    skills: object | None = None  # SkillStore, always available when DB is ready
    mcp: object | None = None  # MCPManager, when any MCP server is configured


_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,), "integer": (int,), "number": (int, float), "boolean": (bool,), "array": (list,), "object": (dict,),
}


def validate_args(schema: dict, args: object) -> dict:
    """Check model-supplied arguments against the tool's schema. Returns a cleaned dict or raises ToolError.

    Supports the subset we use: object with typed properties, required, enum, no unknown keys.
    """
    if not isinstance(args, dict):
        raise ToolError("Arguments must be a JSON object.")
    props = schema.get("properties", {})
    problems = []
    for key in schema.get("required", []):
        if key not in args:
            problems.append(f"missing required argument '{key}'")
    for key, value in args.items():
        if key not in props:
            problems.append(f"unknown argument '{key}' (allowed: {', '.join(props) or 'none'})")
            continue
        spec = props[key]
        want = _TYPES.get(spec.get("type", ""), ())
        bad_bool = isinstance(value, bool) and spec.get("type") in ("integer", "number")
        if want and (not isinstance(value, want) or bad_bool):
            problems.append(f"'{key}' must be of type {spec['type']}")
        elif "enum" in spec and value not in spec["enum"]:
            problems.append(f"'{key}' must be one of {spec['enum']}")
    if problems:
        raise ToolError("Invalid arguments: " + "; ".join(problems) + ".")
    return dict(args)


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if tool.category not in CATEGORIES:
            raise ValueError(f"unknown category {tool.category!r}")
        if tool.name in self._tools:
            raise ValueError(f"tool {tool.name!r} already registered")
        self._tools[tool.name] = tool

    def unregister(self, name: str) -> None:
        """Remove a tool if present (no-op otherwise). Used for dynamic tools, e.g. from MCP servers."""
        self._tools.pop(name, None)

    def unregister_prefix(self, prefix: str) -> None:
        """Remove every tool whose name starts with prefix. Used to drop all of one MCP server's tools."""
        for name in [n for n in self._tools if n.startswith(prefix)]:
            del self._tools[name]

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def all(self) -> list[Tool]:
        return [self._tools[n] for n in self.names()]

    def schemas(self) -> list[dict]:
        return [t.schema() for t in self.all()]


# ---- built-in tools ---------------------------------------------------------------------


SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".pytest_cache", ".mypy_cache", ".next", "target", ".zayona-backups"}
SENSITIVE_SUFFIXES = (".pem", ".key", ".pfx", ".p12")
SENSITIVE_NAMES = {".npmrc", ".pypirc", ".netrc"}


def is_sensitive(path: Path) -> bool:
    """Files that usually hold credentials. The agent never reads them, so secrets cannot end up in prompts or logs."""
    n = path.name.lower()
    if n.startswith(".env") and not n.endswith((".example", ".sample", ".template")):
        return True
    return n in SENSITIVE_NAMES or n.endswith(SENSITIVE_SUFFIXES) or n.startswith(("id_rsa", "id_ed25519", "id_ecdsa"))


def resolve_in_workspace(ctx: ToolContext, raw: str, *, write: bool = False) -> Path:
    """Resolve a path and refuse anything outside the project (.. segments, absolute paths, symlinks)."""
    if ":" in raw or "\0" in raw:  # drive letters, UNC-ish forms and Windows alternate data streams
        raise ToolError(f"Path '{raw}' is outside the workspace. Use paths relative to the workspace folder.")
    root = ctx.workspace.resolve()
    target = (root / raw).resolve()
    if not target.is_relative_to(root):
        raise ToolError(f"Path '{raw}' is outside the workspace. Use paths relative to the workspace folder.")
    parts = target.relative_to(root).parts
    if ".git" in parts:
        raise ToolError("The .git folder is off limits. Use the git_* tools instead.")
    if write and any(p.startswith(".zayona") for p in parts):
        raise ToolError("That location is reserved.")
    return target


def backup_file(ctx: ToolContext, target: Path) -> str:
    """Copy the current version aside before it changes. Returns the version id (a timestamp)."""
    root = ctx.workspace.resolve()
    base = root / ".zayona-backups"
    base.mkdir(exist_ok=True)
    (base / ".gitignore").write_text("*\n", encoding="ascii")  # never pollute the user's git status
    version = datetime.now().strftime("%Y%m%d-%H%M%S")
    n = 0
    while (dest := base / (version if n == 0 else f"{version}-{n}") / target.relative_to(root)).exists():
        n += 1
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(target, dest)
    return dest.relative_to(base).parts[0]


def make_diff(path: str, before: str | None, after: str, limit: int = 3000) -> str:
    import difflib

    a = [] if before is None else before.replace("\r\n", "\n").split("\n")
    b = after.replace("\r\n", "\n").split("\n")
    lines = difflib.unified_diff(a, b, "(new file)" if before is None else f"a/{path}", f"b/{path}", n=2, lineterm="")
    diff = "\n".join(lines)
    return diff if len(diff) <= limit else diff[:limit] + "\n...[diff truncated]"


_OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow,
    ast.USub: operator.neg, ast.UAdd: operator.pos,
}


def _eval(node: ast.AST) -> float:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and (abs(right) > 100 or abs(left) > 1e6):
            raise ToolError("Exponent too large.")
        return _OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.operand))
    raise ToolError("Only numbers and + - * / // % ** ( ) are allowed.")


async def _calculate(args: dict, ctx: ToolContext) -> str:
    try:
        tree = ast.parse(args["expression"].strip(), mode="eval")
        value = _eval(tree.body)
    except ZeroDivisionError:
        raise ToolError("Division by zero.") from None
    except (SyntaxError, RecursionError):
        raise ToolError("That is not a valid arithmetic expression.") from None
    return str(round(value, 10) if isinstance(value, float) else value)


async def _time(args: dict, ctx: ToolContext) -> str:
    return datetime.now().astimezone().strftime("%A %Y-%m-%d %H:%M:%S %Z (UTC%z)")


async def _list_files(args: dict, ctx: ToolContext) -> str:
    target = resolve_in_workspace(ctx, args.get("path", "."))
    if not target.is_dir():
        raise ToolError(f"'{args.get('path', '.')}' is not a folder.")
    rows = sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))
    rows = [p for p in rows if not p.name.startswith(".zayona")]
    if not rows:
        return "(empty folder)"
    return "\n".join(f"{p.name}/" if p.is_dir() else f"{p.name}  ({p.stat().st_size} bytes)" for p in rows[:200])


MAX_READ_BYTES = 200_000
MAX_WRITE_CHARS = 100_000


async def _read_file(args: dict, ctx: ToolContext) -> str:
    target = resolve_in_workspace(ctx, args["path"])
    if is_sensitive(target):
        raise ToolError("That file may contain credentials, so the agent is not allowed to read it.")
    if not target.is_file():
        raise ToolError(f"File '{args['path']}' does not exist.")
    data = target.read_bytes()[:MAX_READ_BYTES]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ToolError("That file is not UTF-8 text.") from None
    if "start" in args or "end" in args:
        lines = text.splitlines()
        a, b = max(int(args.get("start", 1)), 1), int(args.get("end", len(lines)))
        return "\n".join(f"{i}: {line}" for i, line in enumerate(lines[a - 1 : b], start=a)) or "(no lines in that range)"
    return text


async def _write_file(args: dict, ctx: ToolContext) -> str:
    content = args["content"]
    if len(content) > MAX_WRITE_CHARS:
        raise ToolError(f"Content is too large (limit {MAX_WRITE_CHARS} characters).")
    target = resolve_in_workspace(ctx, args["path"], write=True)
    if target.is_dir():
        raise ToolError(f"'{args['path']}' is a folder.")
    note = ""
    if target.exists():  # rollback: the previous version is kept
        note = f" Previous version saved (version {backup_file(ctx, target)}; restore with restore_file)."
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8", newline="")
    return f"Wrote {len(content)} characters to {args['path']}.{note}"


def _write_preview(args: dict, ctx: ToolContext) -> str | None:
    try:
        target = resolve_in_workspace(ctx, args["path"], write=True)
        before = target.read_text(encoding="utf-8") if target.is_file() else None
    except (ToolError, UnicodeDecodeError, OSError):
        return None
    return make_diff(args["path"], before, str(args.get("content", "")))


def builtin_tools() -> list[Tool]:
    def obj(props: dict, required: list[str] | None = None) -> dict:
        return {"type": "object", "properties": props, "required": required or []}

    path = {"type": "string", "description": "Path relative to the workspace folder."}
    return [
        Tool("get_current_time", "Get the current local date and time.", obj({}), "read", _time),
        Tool(
            "calculate", "Evaluate an arithmetic expression exactly. Use this instead of doing maths yourself.",
            obj({"expression": {"type": "string", "description": "e.g. (12.5 * 4) / 3"}}, ["expression"]), "read", _calculate,
        ),
        Tool(
            "list_files", "List files and folders in the workspace.",
            obj({"path": {**path, "description": "Folder relative to the workspace (default: the workspace root)."}}), "read", _list_files,
        ),
        Tool(
            "read_file", "Read a UTF-8 text file. Optional start/end line numbers (1-based) return just that range with line numbers.",
            obj({"path": path, "start": {"type": "integer", "description": "First line."}, "end": {"type": "integer", "description": "Last line."}}, ["path"]),
            "read", _read_file,
        ),
        Tool(
            "write_file", "Create or overwrite a text file in the workspace. Needs the user's approval.",
            obj({"path": path, "content": {"type": "string", "description": "Full new file content."}}, ["path", "content"]),
            "write", _write_file,
            describe=lambda a: f"Write {len(str(a.get('content', '')))} characters to {a.get('path')}",
            preview=_write_preview,
        ),
    ]


def default_registry() -> ToolRegistry:
    from .devtools import dev_tools

    reg = ToolRegistry()
    for t in builtin_tools() + dev_tools():
        reg.register(t)
    return reg


def add_browser_tools(reg: ToolRegistry) -> None:
    from .browsertools import browser_tools

    for t in browser_tools():
        reg.register(t)


def add_memory_tools(reg: ToolRegistry) -> None:
    from .memorytools import memory_tools

    for t in memory_tools():
        reg.register(t)


def add_skill_tools(reg: ToolRegistry) -> None:
    from .skilltools import add_skill_tools as _add
    _add(reg)
