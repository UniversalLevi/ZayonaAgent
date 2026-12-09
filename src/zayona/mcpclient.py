"""MCP (Model Context Protocol) client: connects to external stdio-based MCP servers and exposes
their tools to the agent.

Each server's connection (stdio transport + ClientSession) must stay open for the lifetime of the
connection, so each one runs as its own background asyncio task that owns the connection and serves
tool calls off a queue — mirroring how BrowserManager owns a long-lived Playwright instance.

MCP tools are inherently external code the agent didn't write and the user didn't vet line-by-line,
so every MCP tool call always requires approval (category="external"), with no gate exception.
"""

from __future__ import annotations

import asyncio
import logging

from .tools import Tool, ToolContext, ToolError

log = logging.getLogger("zayona.mcp")

TOOL_PREFIX = "mcp__"
CONNECT_TIMEOUT_S = 15.0
CALL_TIMEOUT_S = 60.0


def mcp_available() -> bool:
    import importlib.util

    return importlib.util.find_spec("mcp") is not None


def tool_name_for(server: str, tool: str) -> str:
    return f"{TOOL_PREFIX}{server}__{tool}"


class McpConnectionError(Exception):
    """Raised when a server fails to connect or disconnects unexpectedly."""


class _ServerConnection:
    """Owns one server's stdio transport + ClientSession for as long as it's connected."""

    def __init__(self, name: str, command: str, args: list[str], env: dict[str, str]):
        self.name = name
        self.command = command
        self.args = args
        self.env = env
        self.status = "connecting"  # connecting|connected|error|disconnected
        self.last_error: str | None = None
        self.tools: list[dict] = []  # [{"name", "description", "input_schema"}]
        self._task: asyncio.Task | None = None
        self._requests: asyncio.Queue | None = None
        self._stop = asyncio.Event()
        self._ready = asyncio.Event()

    async def start(self) -> None:
        self._requests = asyncio.Queue()
        self._task = asyncio.create_task(self._serve(), name=f"mcp-{self.name}")
        try:
            await asyncio.wait_for(self._ready.wait(), timeout=CONNECT_TIMEOUT_S)
        except asyncio.TimeoutError:
            self.status, self.last_error = "error", f"Timed out connecting after {CONNECT_TIMEOUT_S:g}s"

    async def _serve(self) -> None:
        try:
            from mcp import ClientSession
            from mcp.client.stdio import StdioServerParameters, stdio_client
        except ImportError:
            self.status, self.last_error = "error", "The 'mcp' package is not installed (pip install 'zayona[mcp]')."
            self._ready.set()
            return
        try:
            params = StdioServerParameters(command=self.command, args=self.args, env=self.env or None)
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await asyncio.wait_for(session.initialize(), timeout=CONNECT_TIMEOUT_S)
                    result = await session.list_tools()
                    self.tools = [
                        {"name": t.name, "description": t.description or "", "input_schema": t.inputSchema or {"type": "object", "properties": {}}}
                        for t in result.tools
                    ]
                    self.status = "connected"
                    self._ready.set()
                    while not self._stop.is_set():
                        try:
                            tool_name, arguments, fut = await asyncio.wait_for(self._requests.get(), timeout=0.5)
                        except asyncio.TimeoutError:
                            continue
                        try:
                            res = await asyncio.wait_for(session.call_tool(tool_name, arguments), timeout=CALL_TIMEOUT_S)
                            if not fut.done():
                                fut.set_result(res)
                        except Exception as e:  # noqa: BLE001 - relayed to the waiting caller
                            if not fut.done():
                                fut.set_exception(e)
        except Exception as e:  # noqa: BLE001 - connection/startup failure
            self.status, self.last_error = "error", str(e)
        finally:
            if self.status == "connecting":
                self.status = "error"
                self.last_error = self.last_error or "Connection closed before it was ready."
            elif self.status == "connected":
                self.status = "disconnected"
            self._ready.set()
            # Any calls still queued when the connection drops get a clear error, not a hang.
            if self._requests is not None:
                while not self._requests.empty():
                    try:
                        _, _, fut = self._requests.get_nowait()
                        if not fut.done():
                            fut.set_exception(McpConnectionError(f"MCP server '{self.name}' disconnected."))
                    except asyncio.QueueEmpty:
                        break

    async def call_tool(self, tool_name: str, arguments: dict) -> str:
        if self.status != "connected" or self._requests is None:
            raise ToolError(f"MCP server '{self.name}' is not connected ({self.status}): {self.last_error or 'no error recorded'}")
        fut: asyncio.Future = asyncio.get_event_loop().create_future()
        await self._requests.put((tool_name, arguments, fut))
        try:
            result = await asyncio.wait_for(fut, timeout=CALL_TIMEOUT_S + 5)
        except asyncio.TimeoutError:
            raise ToolError(f"MCP tool '{tool_name}' on server '{self.name}' timed out.") from None
        except McpConnectionError as e:
            raise ToolError(str(e)) from None
        texts = [c.text for c in result.content if getattr(c, "type", None) == "text"]
        text = "\n".join(texts) if texts else (str(result.content) if result.content else "(no output)")
        if getattr(result, "isError", False):
            raise ToolError(text)
        return text

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=5)
            except asyncio.TimeoutError:
                self._task.cancel()
            except Exception:
                pass  # noqa: S110 - already logged inside _serve


class MCPManager:
    """Tracks all configured MCP server connections for the lifetime of the app."""

    def __init__(self) -> None:
        self._connections: dict[str, _ServerConnection] = {}

    async def connect(self, name: str, command: str, args: list[str] | None = None,
                       env: dict[str, str] | None = None) -> _ServerConnection:
        if name in self._connections:
            await self.disconnect(name)
        conn = _ServerConnection(name, command, args or [], env or {})
        self._connections[name] = conn
        await conn.start()
        return conn

    async def disconnect(self, name: str) -> None:
        conn = self._connections.pop(name, None)
        if conn is not None:
            await conn.stop()

    def get(self, name: str) -> _ServerConnection | None:
        return self._connections.get(name)

    def all(self) -> list[_ServerConnection]:
        return list(self._connections.values())

    async def close_all(self) -> None:
        for name in list(self._connections):
            await self.disconnect(name)


def _handler_for(server: str, tool_name: str):
    async def handler(args: dict, ctx: ToolContext) -> str:
        mgr = ctx.mcp
        if mgr is None:
            raise ToolError("MCP is not available in this context.")
        conn = mgr.get(server)
        if conn is None:
            raise ToolError(f"MCP server '{server}' is not connected.")
        return await conn.call_tool(tool_name, args)
    return handler


def tools_for_server(server: str, conn: _ServerConnection) -> list[Tool]:
    """Build Tool wrappers for every tool a connected MCP server currently exposes.
    Always category='external' (always asks for approval) — this is code the agent didn't write."""
    out = []
    for t in conn.tools:
        schema = t["input_schema"] if isinstance(t["input_schema"], dict) else {"type": "object", "properties": {}}
        schema.setdefault("type", "object")
        schema.setdefault("properties", {})
        schema.setdefault("required", [])
        out.append(Tool(
            name=tool_name_for(server, t["name"]),
            description=f"[MCP server '{server}'] {t['description'] or t['name']}",
            parameters=schema,
            category="external",
            handler=_handler_for(server, t["name"]),
        ))
    return out
