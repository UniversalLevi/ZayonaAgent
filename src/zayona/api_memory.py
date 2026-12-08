"""REST API for persistent memory."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

router = APIRouter()


def _mem(req: Request):
    return req.app.state.memory


class MemoryIn(BaseModel):
    key: str = Field(..., min_length=1, max_length=200)
    value: str = Field(..., min_length=1, max_length=8000)
    tags: list[str] = Field(default_factory=list)


@router.get("/memory")
def list_memory(req: Request, q: str = "", tag: str = ""):
    mem = _mem(req)
    if q:
        return mem.search(q, limit=50)
    return mem.list(tag=tag or None, limit=100)


@router.post("/memory", status_code=201)
def store_memory(req: Request, body: MemoryIn):
    mem = _mem(req)
    try:
        return mem.set(body.key, body.value, body.tags)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.get("/memory/{key}")
def get_memory(req: Request, key: str):
    entry = _mem(req).get(key)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"No memory with key '{key}'")
    return entry


@router.delete("/memory/{key}", status_code=204)
def delete_memory(req: Request, key: str):
    if not _mem(req).delete(key):
        raise HTTPException(status_code=404, detail=f"No memory with key '{key}'")
