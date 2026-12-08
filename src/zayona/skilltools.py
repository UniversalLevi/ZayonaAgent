"""Agent tools for interacting with skills."""

from __future__ import annotations

from .tools import Tool, ToolContext, ToolRegistry


def _skills_store(ctx: ToolContext):
    store = getattr(ctx, "skills", None)
    if store is None:
        raise RuntimeError("SkillStore not available in this context")
    return store


def _run_skill(ctx: ToolContext, name: str) -> str:
    """Look up a skill by name and return its prompt text so the model can follow it."""
    store = _skills_store(ctx)
    sk = store.get_by_name(name)
    if sk is None:
        # list available
        all_skills = store.list()
        names = ", ".join(s.name for s in all_skills) if all_skills else "(none)"
        return f"Skill {name!r} not found. Available skills: {names}"
    parts = []
    if sk.description:
        parts.append(f"Description: {sk.description}")
    if sk.system_prompt:
        parts.append(f"System context: {sk.system_prompt}")
    parts.append(f"Instructions:\n{sk.prompt}")
    return "\n\n".join(parts)


def _list_skills(ctx: ToolContext) -> str:
    store = _skills_store(ctx)
    skills = store.list()
    if not skills:
        return "No skills saved yet."
    lines = []
    for sk in skills:
        desc = f" — {sk.description}" if sk.description else ""
        lines.append(f"• {sk.name}{desc}")
    return "\n".join(lines)


def add_skill_tools(registry: ToolRegistry) -> None:
    registry.register(Tool(
        name="skill_load",
        description=(
            "Load a saved skill by name and get its instructions. "
            "Call this when the user asks you to use a specific skill or workflow. "
            "The returned text is the skill's prompt — read and follow it."
        ),
        category="read",
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Exact skill name to load"},
            },
            "required": ["name"],
        },
        handler=lambda ctx, **kw: _run_skill(ctx, kw["name"]),
    ))

    registry.register(Tool(
        name="skill_list",
        description="List all saved skills with their names and descriptions.",
        category="read",
        parameters={"type": "object", "properties": {}, "required": []},
        handler=lambda ctx, **kw: _list_skills(ctx),
    ))
