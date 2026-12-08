"""Memory tools: store, recall, delete, list."""

from __future__ import annotations

from .tools import Tool, ToolContext, ToolError


def _store(ctx: ToolContext) -> Tool:
    mem = ctx.memory
    if mem is None:
        raise ToolError("Memory is not available.")
    return mem


def _obj(*required: str, **extra: dict) -> dict:
    props = {k: {"type": "string"} for k in required}
    props.update(extra)
    return {"type": "object", "properties": props, "required": list(required)}


async def _memory_store(args: dict, ctx: ToolContext) -> str:
    mem = ctx.memory
    if mem is None:
        raise ToolError("Memory is not available.")
    tags = [t.strip() for t in args.get("tags", "").split(",") if t.strip()]
    entry = mem.set(args["key"], args["value"], tags)
    return f"Stored memory '{entry['key']}'."


async def _memory_recall(args: dict, ctx: ToolContext) -> str:
    mem = ctx.memory
    if mem is None:
        raise ToolError("Memory is not available.")
    q = args.get("query", "").strip()
    if not q:
        raise ToolError("Provide a 'query' to search memories.")
    # Try exact key first
    exact = mem.get(q)
    if exact:
        tags_part = f" [tags: {', '.join(exact['tags'])}]" if exact["tags"] else ""
        return f"Memory '{exact['key']}'{tags_part}:\n{exact['value']}"
    results = mem.search(q, limit=5)
    if not results:
        return f"No memories found for '{q}'."
    lines = [f"Found {len(results)} memory/memories matching '{q}':"]
    for r in results:
        tags_part = f" [tags: {', '.join(r['tags'])}]" if r["tags"] else ""
        lines.append(f"- {r['key']}{tags_part}: {r['value'][:300]}")
    return "\n".join(lines)


async def _memory_delete(args: dict, ctx: ToolContext) -> str:
    mem = ctx.memory
    if mem is None:
        raise ToolError("Memory is not available.")
    deleted = mem.delete(args["key"])
    return f"Deleted memory '{args['key']}'." if deleted else f"No memory found with key '{args['key']}'."


async def _memory_list(args: dict, ctx: ToolContext) -> str:
    mem = ctx.memory
    if mem is None:
        raise ToolError("Memory is not available.")
    tag = args.get("tag", "").strip() or None
    entries = mem.list(tag=tag, limit=50)
    if not entries:
        return "No memories stored yet." if not tag else f"No memories with tag '{tag}'."
    lines = [f"{len(entries)} memory/memories" + (f" tagged '{tag}'" if tag else "") + ":"]
    for e in entries:
        tags_part = f" [{', '.join(e['tags'])}]" if e["tags"] else ""
        lines.append(f"- {e['key']}{tags_part}: {e['value'][:200]}")
    return "\n".join(lines)


def _describe_store(args: dict) -> str:
    return f"Store memory '{args.get('key', '')}'"


def memory_tools() -> list[Tool]:
    return [
        Tool(
            "memory_store",
            "Store a persistent fact or preference. Use a short descriptive key (e.g. 'user_name', 'preferred_language'). "
            "Comma-separate tags to group related entries.",
            {
                "type": "object",
                "properties": {
                    "key": {"type": "string", "description": "Short unique identifier, e.g. 'user_timezone'"},
                    "value": {"type": "string", "description": "The fact or value to store"},
                    "tags": {"type": "string", "description": "Optional comma-separated tags, e.g. 'preference,user'"},
                },
                "required": ["key", "value"],
            },
            "write",
            _memory_store,
            describe=_describe_store,
        ),
        Tool(
            "memory_recall",
            "Look up stored memories by key (exact) or free-text search. "
            "Use this to retrieve facts you stored earlier about the user.",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Key or search terms"},
                },
                "required": ["query"],
            },
            "read",
            _memory_recall,
        ),
        Tool(
            "memory_delete",
            "Delete a stored memory by its exact key.",
            {
                "type": "object",
                "properties": {
                    "key": {"type": "string"},
                },
                "required": ["key"],
            },
            "write",
            _memory_delete,
            describe=lambda a: f"Delete memory '{a.get('key', '')}'",
        ),
        Tool(
            "memory_list",
            "List all stored memories, optionally filtered by tag.",
            {
                "type": "object",
                "properties": {
                    "tag": {"type": "string", "description": "Optional tag to filter by"},
                },
                "required": [],
            },
            "read",
            _memory_list,
        ),
    ]
