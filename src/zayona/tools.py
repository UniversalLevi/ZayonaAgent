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

    @property
    def requires_approval(self) -> bool:
        return self.category != "read"

    def schema(self) -> dict:  # the shape Ollama / OpenAI-style providers expect
        return {"type": "function", "function": {"name": self.name, "description": self.description, "parameters": self.parameters}}

    def public(self) -> dict:
        return {
            "name": self.name, "description": self.description, "parameters": self.parameters,
            "category": self.category, "requires_approval": self.requires_approval,
        }


@dataclass
class ToolContext:
    workspace: Path
    max_output: int = 4000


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

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def all(self) -> list[Tool]:
        return [self._tools[n] for n in self.names()]

    def schemas(self) -> list[dict]:
        return [t.schema() for t in self.all()]


# ---- built-in tools ---------------------------------------------------------------------


def resolve_in_workspace(ctx: ToolContext, raw: str) -> Path:
    """Resolve a path and refuse anything outside the workspace (.. segments, absolute paths, symlinks)."""
    if ":" in raw or "\0" in raw:  # drive letters, UNC-ish forms and Windows alternate data streams
        raise ToolError(f"Path '{raw}' is outside the workspace. Use paths relative to the workspace folder.")
    root = ctx.workspace.resolve()
    target = (root / raw).resolve()
    if not target.is_relative_to(root):
        raise ToolError(f"Path '{raw}' is outside the workspace. Use paths relative to the workspace folder.")
    return target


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
    if not target.is_file():
        raise ToolError(f"File '{args['path']}' does not exist.")
    data = target.read_bytes()[:MAX_READ_BYTES]
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise ToolError("That file is not UTF-8 text.") from None


async def _write_file(args: dict, ctx: ToolContext) -> str:
    content = args["content"]
    if len(content) > MAX_WRITE_CHARS:
        raise ToolError(f"Content is too large (limit {MAX_WRITE_CHARS} characters).")
    target = resolve_in_workspace(ctx, args["path"])
    if target.is_dir():
        raise ToolError(f"'{args['path']}' is a folder.")
    if any(part.startswith(".zayona") for part in target.relative_to(ctx.workspace.resolve()).parts):
        raise ToolError("That location is reserved.")
    backup_note = ""
    if target.exists():  # rollback: the previous version is kept
        trash = ctx.workspace.resolve() / ".zayona-backups"
        trash.mkdir(exist_ok=True)
        backup = trash / f"{datetime.now():%Y%m%d-%H%M%S}-{target.name}"
        shutil.copy2(target, backup)
        backup_note = f" Previous version saved as .zayona-backups/{backup.name}."
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8", newline="")
    return f"Wrote {len(content)} characters to {args['path']}.{backup_note}"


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
        Tool("read_file", "Read a UTF-8 text file from the workspace.", obj({"path": path}, ["path"]), "read", _read_file),
        Tool(
            "write_file", "Create or overwrite a text file in the workspace. Needs the user's approval.",
            obj({"path": path, "content": {"type": "string", "description": "Full new file content."}}, ["path", "content"]),
            "write", _write_file,
            describe=lambda a: f"Write {len(str(a.get('content', '')))} characters to {a.get('path')}",
        ),
    ]


def default_registry() -> ToolRegistry:
    reg = ToolRegistry()
    for t in builtin_tools():
        reg.register(t)
    return reg
