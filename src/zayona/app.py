"""FastAPI application factory."""

import logging
import secrets
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException

from . import __version__
from .config import Settings, get_settings
from .logging_setup import setup_logging
from .ollama_health import check_ollama

log = logging.getLogger("zayona.app")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        setup_logging(settings)
        app.state.started_at = time.time()
        # Shutdown token: readable only via the local filesystem, so a web page cannot stop the server.
        app.state.token = secrets.token_urlsafe(32)
        token_file = settings.data_dir / "zayona.token"
        token_file.write_text(app.state.token, encoding="ascii")
        log.info("Zayona %s starting on %s:%s", __version__, settings.host, settings.port)
        status = await check_ollama(settings.ollama_url, settings.ollama_timeout_s)
        if status.available:
            log.info("Ollama OK, %d model(s) installed", len(status.models))
        else:
            log.warning("Ollama unavailable at startup: %s", status.error)
        yield
        token_file.unlink(missing_ok=True)
        log.info("Zayona shutting down")

    app = FastAPI(title="Zayona Agent", version=__version__, lifespan=lifespan)

    @app.get("/health")
    async def health():
        status = await check_ollama(settings.ollama_url, settings.ollama_timeout_s)
        model_ready = settings.default_model in status.models
        return {
            "status": "ok" if status.available else "degraded",
            "version": __version__,
            "uptime_s": round(time.time() - app.state.started_at, 1),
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
