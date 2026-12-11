"""FastAPI application factory."""

import asyncio
import logging
import secrets
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from . import __version__
from .agent import AgentService
from .api_agent import router as agent_router
from .api_memory import router as memory_router
from .api_browser import router as browser_router
from .api_chat import router as chat_router
from .api_filesystem import router as filesystem_router
from .api_projects import router as projects_router
from .api_skills import router as skills_router
from .api_mcp import router as mcp_router
from .api_system import router as system_router
from .projects import ProjectManager
from .browser import BrowserManager, playwright_available
from .embeddings import try_embed_text
from .memory import MemoryStore
from .skills import SkillStore
from .scheduler import Scheduler, TaskStore
from .mcpclient import MCPManager, mcp_available, tools_for_server
from .mcpservers import McpServer, McpServerStore
from .tools import add_browser_tools, add_memory_tools, add_skill_tools, default_registry
from .api_conversations import router as conversations_router
from .chat import BusyError, ChatService
from .context import ContextTooLargeError
from .config import Settings, get_settings
from .db import init_database
from .logging_setup import setup_logging
from .ollama_health import check_ollama
from .ollama_provider import OllamaProvider
from .provider import ModelNotFoundError, ModelProvider, ProviderError, ProviderTimeout, ProviderUnavailable
from .repository import NotFoundError
from .security import LocalOnlyMiddleware

log = logging.getLogger("zayona.app")

# The dashboard renders untrusted model output, so it gets a strict policy: only our own scripts and
# styles, no framing (clickjacking), no third-party requests of any kind (local-first).
class SecureStaticFiles(StaticFiles):
    def file_response(self, *args, **kwargs):
        resp = super().file_response(*args, **kwargs)
        resp.headers.update(DASHBOARD_HEADERS)
        return resp


DASHBOARD_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def create_app(settings: Settings | None = None, provider: ModelProvider | None = None) -> FastAPI:
    settings = settings or get_settings()
    provider = provider or OllamaProvider(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        setup_logging(settings)
        app.state.started_at = time.time()
        log.info("Zayona %s starting on %s:%s", __version__, settings.host, settings.port)
        settings.workspace.mkdir(parents=True, exist_ok=True)  # the default project's folder must exist up front
        app.state.engine = init_database(settings)  # raises, leaving the file untouched, if corrupt
        app.state.session_factory = sessionmaker(app.state.engine, expire_on_commit=False)
        app.state.settings = settings
        app.state.provider = provider
        app.state.chat = ChatService(settings, provider, app.state.session_factory)
        app.state.registry = default_registry()
        app.state.projects = ProjectManager(settings, app.state.session_factory)
        embedder = None
        if settings.embedding_model:
            def embedder(text: str, _settings=settings) -> list[float] | None:
                return try_embed_text(_settings.ollama_url, _settings.embedding_model, text, _settings.embedding_timeout_s)
        app.state.memory = MemoryStore(app.state.engine, embedder=embedder, embedding_model=settings.embedding_model or None)
        add_memory_tools(app.state.registry)
        app.state.skills = SkillStore(app.state.engine)
        add_skill_tools(app.state.registry)
        app.state.browser = None
        if settings.browser_enabled and playwright_available():
            app.state.browser = BrowserManager(settings)
            add_browser_tools(app.state.registry)
        app.state.agent = AgentService(settings, provider, app.state.session_factory, app.state.chat, app.state.registry, app.state.projects, app.state.browser, app.state.memory)
        app.state.agent.skills = app.state.skills
        if (n := app.state.agent.recover_interrupted()):
            log.warning("Marked %d interrupted agent run(s) as cancelled", n)
        app.state.task_store = TaskStore(app.state.engine)
        app.state.scheduler = Scheduler(app.state.task_store, app.state.agent, app.state.session_factory)
        app.state.scheduler.start()

        app.state.mcp = MCPManager()
        app.state.mcp_servers = McpServerStore(app.state.engine)
        app.state.agent.mcp = app.state.mcp

        async def _sync_mcp_tools(name: str, conn) -> None:
            app.state.registry.unregister_prefix(f"mcp__{name}__")
            if conn is not None and conn.status == "connected":
                for t in tools_for_server(name, conn):
                    app.state.registry.register(t)

        async def mcp_connect(srv: McpServer) -> None:
            conn = await app.state.mcp.connect(srv.name, srv.command, srv.args, srv.env)
            await _sync_mcp_tools(srv.name, conn)
            try:
                app.state.mcp_servers.update(srv.id, status=conn.status, last_error=conn.last_error, tool_count=len(conn.tools))
            except KeyError:
                pass  # server was deleted while connecting

        async def mcp_disconnect(name: str) -> None:
            await app.state.mcp.disconnect(name)
            await _sync_mcp_tools(name, None)
            srv = app.state.mcp_servers.get_by_name(name)
            if srv is not None:
                app.state.mcp_servers.update(srv.id, status="disconnected", tool_count=0)

        app.state.mcp_connect = mcp_connect
        app.state.mcp_disconnect = mcp_disconnect

        if mcp_available():
            for srv in app.state.mcp_servers.list():
                if srv.enabled:
                    asyncio.create_task(mcp_connect(srv))  # best-effort; a slow/broken server must not block startup
        else:
            for srv in app.state.mcp_servers.list():
                if srv.enabled:
                    app.state.mcp_servers.update(srv.id, status="error", last_error="The 'mcp' package is not installed (pip install 'zayona[mcp]').")

        # Shutdown token: readable only via the local filesystem, so a web page cannot stop the server.
        app.state.token = secrets.token_urlsafe(32)
        token_file = settings.data_dir / "zayona.token"
        token_file.write_text(app.state.token, encoding="ascii")
        status = await check_ollama(settings.ollama_url, settings.ollama_timeout_s)
        if status.available:
            log.info("Ollama OK, %d model(s) installed", len(status.models))
        else:
            log.warning("Ollama unavailable at startup: %s", status.error)
        yield
        await app.state.scheduler.stop()
        await app.state.mcp.close_all()
        token_file.unlink(missing_ok=True)
        await app.state.chat.shutdown()
        if app.state.browser is not None:
            await app.state.browser.close()
        await provider.aclose()
        app.state.engine.dispose()
        log.info("Zayona shutting down")

    app = FastAPI(title="Zayona Agent", version=__version__, lifespan=lifespan)
    app.add_middleware(LocalOnlyMiddleware, ports={settings.port, 5173, 4173})
    app.include_router(conversations_router)
    app.include_router(chat_router)
    app.include_router(agent_router)
    app.include_router(projects_router)
    app.include_router(memory_router)
    app.include_router(skills_router)
    app.include_router(mcp_router)
    app.include_router(system_router)
    app.include_router(filesystem_router)
    app.include_router(browser_router)

    @app.exception_handler(NotFoundError)
    async def not_found_handler(_request: Request, exc: NotFoundError):
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    def _err(status: int):
        async def handler(_request: Request, exc: Exception):
            return JSONResponse(status_code=status, content={"detail": str(exc)})

        return handler

    app.add_exception_handler(BusyError, _err(409))
    app.add_exception_handler(ContextTooLargeError, _err(413))
    app.add_exception_handler(ModelNotFoundError, _err(404))
    app.add_exception_handler(ProviderUnavailable, _err(503))
    app.add_exception_handler(ProviderTimeout, _err(504))
    app.add_exception_handler(ProviderError, _err(502))

    @app.exception_handler(SQLAlchemyError)
    async def database_error_handler(_request: Request, exc: SQLAlchemyError):
        log.error("Database error: %s", exc)
        return JSONResponse(
            status_code=503,
            content={"detail": "Database error. The change was not saved. See data/logs/zayona.log."},
        )

    @app.get("/ping")
    async def ping():
        """Cheap liveness check that never touches Ollama (used by the CLI to detect a running backend)."""
        return {"ok": True}

    @app.get("/health")
    async def health():
        status = await check_ollama(settings.ollama_url, settings.ollama_timeout_s)
        model_ready = settings.default_model in status.models
        try:
            with app.state.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            db_ok = True
        except SQLAlchemyError:
            db_ok = False
        return {
            "status": "ok" if status.available and db_ok else "degraded",
            "version": __version__,
            "uptime_s": round(time.time() - app.state.started_at, 1),
            "database": {"ok": db_ok},
            "ollama": {
                "available": status.available,
                "error": status.error,
                "models": status.models,
                "default_model": settings.default_model,
                "default_model_installed": model_ready,
            },
        }

    @app.get("/config")
    async def effective_config():
        """Read-only view of the effective settings (none are secrets). Change them via env vars/.env."""
        return settings.model_dump(mode="json")

    @app.post("/admin/shutdown")
    async def shutdown(x_zayona_token: str | None = Header(default=None)):
        if not x_zayona_token or not secrets.compare_digest(x_zayona_token, app.state.token):
            raise HTTPException(status_code=403, detail="Invalid or missing token")
        server = getattr(app.state, "server", None)
        if server is None:
            raise HTTPException(status_code=503, detail="Not running under the Zayona launcher")
        log.info("Shutdown requested")
        server.should_exit = True
        return {"status": "shutting down"}

    # Dashboard (built React app). Registered last so every API route above wins.
    dist = settings.dashboard_dir
    if (dist / "index.html").is_file():
        if (dist / "assets").is_dir():
            app.mount("/assets", SecureStaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/", include_in_schema=False)
        async def dashboard_index():
            return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache", **DASHBOARD_HEADERS})

        @app.get("/{path:path}", include_in_schema=False)
        async def dashboard_file(path: str):
            target = (dist / path).resolve()
            if target.is_file() and target.is_relative_to(dist.resolve()):
                return FileResponse(target, headers=DASHBOARD_HEADERS)
            return JSONResponse(status_code=404, content={"detail": "Not Found"})
    else:

        @app.get("/", include_in_schema=False)
        async def root():
            return {
                "name": "Zayona Agent",
                "version": __version__,
                "dashboard": "not built yet",
                "api_docs": "/docs",
            }

    return app
