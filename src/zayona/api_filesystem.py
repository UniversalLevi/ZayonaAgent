"""Read-only REST API for browsing the active project's workspace (dashboard Filesystem page).

This is deliberately read-only: creating, editing and deleting files is the dev agent's job (via its
file/edit tools, which need the user's approval each time). This API reuses the exact same workspace
path-guard and sensitive-file blocklist as those tools (`resolve_in_workspace` / `is_sensitive` from
`tools.py`), so the dashboard can never escape the workspace or reveal a blocked file either.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from .tools import ToolContext, ToolError, is_sensitive, resolve_in_workspace

router = APIRouter()

# A text preview is capped well below the dev agent's own read limit so the dashboard never has to
# render a huge blob; this is a separate, smaller cap than MAX_READ_BYTES on purpose.
MAX_PREVIEW_BYTES = 1_000_000


def _ctx(request: Request) -> ToolContext:
    """A ToolContext scoped to the active project, built the same way the agent builds one."""
    _name, root = request.app.state.projects.active()
    return ToolContext(root)


def _resolve(ctx: ToolContext, raw: str) -> Path:
    """Resolve path, translating the dev-tool's ToolError into the matching HTTP error."""
    try:
        return resolve_in_workspace(ctx, raw)
    except ToolError as e:
        raise HTTPException(400, str(e)) from None


class EntryOut(BaseModel):
    name: str
    is_dir: bool
    size: int | None = None
    modified_at: datetime


class TreeOut(BaseModel):
    path: str
    entries: list[EntryOut]


class FileOut(BaseModel):
    path: str
    content: str
    size: int
    modified_at: datetime


def _entry(p: Path) -> EntryOut | None:
    if is_sensitive(p):
        return None
    try:
        st = p.stat()
    except OSError:
        return None
    return EntryOut(
        name=p.name,
        is_dir=p.is_dir(),
        size=None if p.is_dir() else st.st_size,
        modified_at=datetime.fromtimestamp(st.st_mtime),
    )


@router.get("/filesystem/tree", response_model=TreeOut)
async def filesystem_tree(request: Request, path: str = ""):
    ctx = _ctx(request)
    raw = path.strip().lstrip("/")
    target = _resolve(ctx, raw or ".")
    if is_sensitive(target):
        raise HTTPException(404, "Not found.")
    if not target.exists():
        raise HTTPException(404, f"'{path}' does not exist.")
    if not target.is_dir():
        raise HTTPException(400, f"'{path}' is not a folder.")
    entries = [e for e in (_entry(p) for p in sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))) if e is not None]
    return TreeOut(path=raw, entries=entries)


@router.get("/filesystem/file", response_model=FileOut)
async def filesystem_file(request: Request, path: str):
    ctx = _ctx(request)
    raw = path.strip().lstrip("/")
    if not raw:
        raise HTTPException(400, "path is required.")
    target = _resolve(ctx, raw)
    if is_sensitive(target):
        raise HTTPException(404, "Not found.")
    if not target.exists():
        raise HTTPException(404, f"'{path}' does not exist.")
    if not target.is_file():
        raise HTTPException(400, f"'{path}' is not a file.")
    st = target.stat()
    if st.st_size > MAX_PREVIEW_BYTES:
        raise HTTPException(413, f"File is too large to preview ({st.st_size} bytes; limit {MAX_PREVIEW_BYTES}).")
    data = target.read_bytes()
    try:
        content = data.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(415, "That file is not UTF-8 text and cannot be previewed.") from None
    return FileOut(path=raw, content=content, size=st.st_size, modified_at=datetime.fromtimestamp(st.st_mtime))
