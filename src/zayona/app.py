"""FastAPI application factory."""

import logging
import secrets
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from . import __version__
from .api_chat import router as chat_router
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

log = logging.getLogger("zayona.app")


def create_app(settings: Settings | None = None, provider: ModelProvider | None = None) -> FastAPI:
    settings = settings or get_settings()
    provider = provider or OllamaProvider(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        setup_logging(settings)
        app.state.started_at = time.time()
        log.info("Zayona %s starting on %s:%s", __version__, settings.host, settings.port)
        app.state.engine = init_database(settings)  # raises, leaving the file untouched, if corrupt
        app.state.session_factory = sessionmaker(app.state.engine, expire_on_commit=False)
        app.state.settings = settings
        app.state.provider = provider
        app.state.chat = ChatService(settings, provider, app.state.session_factory)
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
        token_file.unlink(missing_ok=True)
        await app.state.chat.shutdown()
        await provider.aclose()
        app.state.engine.dispose()
        log.info("Zayona shutting down")

    app = FastAPI(title="Zayona Agent", version=__version__, lifespan=lifespan)
    app.include_router(conversations_router)
    app.include_router(chat_router)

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

    return app
