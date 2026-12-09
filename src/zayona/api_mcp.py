"""REST API for MCP (Model Context Protocol) server connections."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .mcpservers import McpServer, McpServerStore

router = APIRouter()


def _servers(request: Request) -> McpServerStore:
    return request.app.state.mcp_servers


class McpServerIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    command: str = Field(..., min_length=1, max_length=500)
    args: list[str] = []
    env: dict[str, str] = {}
    enabled: bool = True


class McpServerOut(BaseModel):
    id: str
    name: str
    command: str
    args: list[str]
    env: dict[str, str]
    enabled: bool
    status: str
    last_error: str | None
    tool_count: int
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_orm(cls, srv: McpServer) -> "McpServerOut":
        return cls(
            id=srv.id, name=srv.name, command=srv.command, args=srv.args, env=srv.env,
            enabled=srv.enabled, status=srv.status, last_error=srv.last_error,
            tool_count=srv.tool_count, created_at=srv.created_at, updated_at=srv.updated_at,
        )


class McpServerPatch(BaseModel):
    name: str | None = None
    command: str | None = None
    args: list[str] | None = None
    env: dict[str, str] | None = None
    enabled: bool | None = None


class McpToolOut(BaseModel):
    name: str
    description: str


@router.get("/mcp/servers", response_model=list[McpServerOut])
async def list_servers(store: Annotated[McpServerStore, Depends(_servers)]):
    return [McpServerOut.from_orm(s) for s in store.list()]


@router.post("/mcp/servers", response_model=McpServerOut, status_code=201)
async def create_server(body: McpServerIn, request: Request, store: Annotated[McpServerStore, Depends(_servers)]):
    try:
        srv = store.create(name=body.name, command=body.command, args=body.args, env=body.env, enabled=body.enabled)
    except ValueError as e:
        raise HTTPException(422, str(e))
    if body.enabled:
        await request.app.state.mcp_connect(srv)
    return McpServerOut.from_orm(store.get(srv.id))


@router.get("/mcp/servers/{server_id}", response_model=McpServerOut)
async def get_server(server_id: str, store: Annotated[McpServerStore, Depends(_servers)]):
    try:
        return McpServerOut.from_orm(store.get(server_id))
    except KeyError:
        raise HTTPException(404, f"MCP server not found: {server_id}")


@router.get("/mcp/servers/{server_id}/tools", response_model=list[McpToolOut])
async def server_tools(server_id: str, request: Request, store: Annotated[McpServerStore, Depends(_servers)]):
    try:
        srv = store.get(server_id)
    except KeyError:
        raise HTTPException(404, f"MCP server not found: {server_id}")
    conn = request.app.state.mcp.get(srv.name)
    if conn is None:
        return []
    return [McpToolOut(name=t["name"], description=t["description"]) for t in conn.tools]


@router.patch("/mcp/servers/{server_id}", response_model=McpServerOut)
async def patch_server(server_id: str, body: McpServerPatch, request: Request, store: Annotated[McpServerStore, Depends(_servers)]):
    updates = body.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(422, "No fields to update")
    try:
        old_name = store.get(server_id).name  # the live connection is keyed by the name before this edit
        srv = store.update(server_id, **updates)
    except KeyError:
        raise HTTPException(404, f"MCP server not found: {server_id}")
    except ValueError as e:
        raise HTTPException(422, str(e))
    # Reconnect to apply any change (new command/args/env, renamed, or enabled toggled).
    await request.app.state.mcp_disconnect(old_name)
    if srv.enabled:
        await request.app.state.mcp_connect(srv)
    return McpServerOut.from_orm(store.get(server_id))


@router.post("/mcp/servers/{server_id}/reconnect", response_model=McpServerOut)
async def reconnect_server(server_id: str, request: Request, store: Annotated[McpServerStore, Depends(_servers)]):
    try:
        srv = store.get(server_id)
    except KeyError:
        raise HTTPException(404, f"MCP server not found: {server_id}")
    await request.app.state.mcp_connect(srv)
    return McpServerOut.from_orm(store.get(server_id))


@router.delete("/mcp/servers/{server_id}", status_code=204)
async def delete_server(server_id: str, request: Request, store: Annotated[McpServerStore, Depends(_servers)]):
    try:
        srv = store.get(server_id)
    except KeyError:
        raise HTTPException(404, f"MCP server not found: {server_id}")
    await request.app.state.mcp_disconnect(srv.name)
    store.delete(server_id)
