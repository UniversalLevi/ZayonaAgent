"""Persisted configuration for MCP (Model Context Protocol) server connections."""

from __future__ import annotations

import json
import uuid
from datetime import datetime

from sqlalchemy import Boolean, Integer, String, Text, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from .models import Base, UTCDateTime, utcnow


class McpServer(Base):
    __tablename__ = "mcp_servers"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    name: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    command: Mapped[str] = mapped_column(String(500), nullable=False)
    args_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    env_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="disconnected")
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    tool_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)

    @property
    def args(self) -> list[str]:
        return json.loads(self.args_json)

    @property
    def env(self) -> dict[str, str]:
        return json.loads(self.env_json)


class McpServerStore:
    """CRUD for MCP server configs. Connection state (status/last_error/tool_count) is also
    persisted here so the dashboard/CLI can show it without going through MCPManager directly."""

    def __init__(self, engine) -> None:
        self._engine = engine

    def _session(self) -> Session:
        from sqlalchemy.orm import Session as _Session
        return _Session(self._engine)

    def create(self, *, name: str, command: str, args: list[str] | None = None,
               env: dict[str, str] | None = None, enabled: bool = True) -> McpServer:
        if not name.strip():
            raise ValueError("Server name cannot be blank")
        if not command.strip():
            raise ValueError("Command cannot be blank")
        with self._session() as s:
            srv = McpServer(
                name=name.strip(), command=command.strip(),
                args_json=json.dumps(args or []), env_json=json.dumps(env or {}),
                enabled=enabled,
            )
            s.add(srv)
            try:
                s.commit()
            except IntegrityError:
                s.rollback()
                raise ValueError(f"An MCP server named {name.strip()!r} already exists") from None
            s.refresh(srv)
            return srv

    def list(self) -> list[McpServer]:
        with self._session() as s:
            return s.execute(select(McpServer).order_by(McpServer.name)).scalars().all()

    def get(self, server_id: str) -> McpServer:
        with self._session() as s:
            srv = s.get(McpServer, server_id)
            if srv is None:
                raise KeyError(f"MCP server not found: {server_id}")
            return srv

    def get_by_name(self, name: str) -> McpServer | None:
        with self._session() as s:
            return s.execute(select(McpServer).where(McpServer.name == name)).scalar_one_or_none()

    def update(self, server_id: str, **fields) -> McpServer:
        allowed = {"name", "command", "args", "env", "enabled", "status", "last_error", "tool_count"}
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"Unknown fields: {bad}")
        with self._session() as s:
            srv = s.get(McpServer, server_id)
            if srv is None:
                raise KeyError(f"MCP server not found: {server_id}")
            for k, v in fields.items():
                if k == "args":
                    srv.args_json = json.dumps(v)
                elif k == "env":
                    srv.env_json = json.dumps(v)
                else:
                    setattr(srv, k, v)
            srv.updated_at = utcnow()
            try:
                s.commit()
            except IntegrityError:
                s.rollback()
                raise ValueError(f"An MCP server named {fields.get('name')!r} already exists") from None
            s.refresh(srv)
            return srv

    def delete(self, server_id: str) -> None:
        with self._session() as s:
            srv = s.get(McpServer, server_id)
            if srv is None:
                raise KeyError(f"MCP server not found: {server_id}")
            s.delete(srv)
            s.commit()
