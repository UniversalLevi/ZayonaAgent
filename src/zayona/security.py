"""Browser-facing protections for a localhost-only API.

Binding to 127.0.0.1 stops other computers, but not web pages you visit: a page can make your
browser call http://127.0.0.1:PORT, and DNS rebinding can make an attacker's hostname resolve
to it. So we (1) only answer requests whose Host header is local, and (2) refuse state-changing
requests carrying an Origin header from anywhere but our own pages. Requests without an Origin
header (the CLI, curl, scripts) are unaffected. Pure ASGI so streaming/disconnect handling is untouched.
"""

import logging
from urllib.parse import urlsplit

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

log = logging.getLogger("zayona.security")

LOCAL_HOSTNAMES = {"127.0.0.1", "localhost", "::1"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


class LocalOnlyMiddleware:
    def __init__(self, app: ASGIApp, ports: set[int]):
        self.app = app
        self.ports = ports  # the backend's own port plus the Vite dev/preview ports

    def _origin_allowed(self, origin: str) -> bool:
        try:
            parts = urlsplit(origin)
            return parts.scheme == "http" and parts.hostname in LOCAL_HOSTNAMES and parts.port in self.ports
        except ValueError:
            return False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        try:
            hostname = urlsplit("//" + headers.get("host", "")).hostname
        except ValueError:
            hostname = None
        if hostname not in LOCAL_HOSTNAMES:
            log.warning("Rejected request with non-local Host header: %r", headers.get("host"))
            await JSONResponse({"detail": "Forbidden: this API only answers local requests."}, 403)(scope, receive, send)
            return
        origin = headers.get("origin")
        if origin is not None and scope["method"] not in SAFE_METHODS and not self._origin_allowed(origin):
            log.warning("Rejected %s from foreign Origin %r", scope["method"], origin)
            await JSONResponse({"detail": "Forbidden: cross-site request refused."}, 403)(scope, receive, send)
            return
        await self.app(scope, receive, send)
