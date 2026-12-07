"""Browser session management with the safety policy for web automation.

Policy (enforced on every network request, not just on the tool calls):
- only http(s) pages; never localhost / private / link-local addresses (that would let a web page reach Zayona
  itself or the user's network) unless browser_allow_local is set;
- the top-level page can only navigate to hosts the user approved (a new host needs approval via browser_open);
- downloads and permission prompts (camera, location, ...) are off; each session starts logged out in a fresh profile.
Web content is untrusted data: it can never grant itself approval, because approvals come only from the user.
"""

import asyncio
import ipaddress
import logging
import socket
import time
from urllib.parse import urljoin, urlsplit

from .config import Settings
from .tools import ToolError

log = logging.getLogger("zayona.browser")

INSTALL_HINT = "Browser automation needs Playwright: run  pip install playwright  then  python -m playwright install chromium"


def playwright_available() -> bool:
    import importlib.util

    return importlib.util.find_spec("playwright") is not None


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def validate_url(url: str) -> str:
    """Return the host of an http(s) URL or raise ToolError."""
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ToolError("Only http:// and https:// addresses can be opened.")
    if parts.username or parts.password:
        raise ToolError("Addresses containing a username or password are not allowed.")
    return parts.hostname.lower()


def _public_ip(ip: str) -> bool:
    a = ipaddress.ip_address(ip)
    if getattr(a, "ipv4_mapped", None):
        a = a.ipv4_mapped
    return a.is_global


class BrowserManager:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.approved_hosts: set[str] = set()
        self.blocked_navigations: list[str] = []
        self._pw = self._browser = self._context = self._page = None
        self._lock = asyncio.Lock()
        self._host_cache: dict[str, bool] = {}
        self._last_used = time.monotonic()
        self._reaper: asyncio.Task | None = None

    # -- network policy ---------------------------------------------------------------------------

    async def host_allowed(self, host: str) -> bool:
        if self.settings.browser_allow_local and host in ("localhost", "127.0.0.1", "::1"):
            return True
        if host in self._host_cache:
            return self._host_cache[host]
        try:
            infos = await asyncio.to_thread(socket.getaddrinfo, host, None)
            ok = bool(infos) and all(_public_ip(i[4][0]) for i in infos)
        except (socket.gaierror, ValueError):
            ok = False
        if self.settings.browser_allow_local and not ok:
            ok = True
        self._host_cache[host] = ok
        return ok

    async def _route(self, route) -> None:
        req = route.request
        url = req.url
        scheme = urlsplit(url).scheme
        if scheme in ("data", "blob", "about"):
            return await route.continue_()
        host = host_of(url)
        if scheme not in ("http", "https", "ws", "wss") or not host or not await self.host_allowed(host):
            log.info("Blocked request to %s", url[:120])
            return await route.abort()
        is_main_nav = req.is_navigation_request() and req.frame == self._page.main_frame
        if is_main_nav and host not in self.approved_hosts:
            self.blocked_navigations.append(host)
            log.info("Blocked navigation to unapproved host %s", host)
            return await route.abort()
        if scheme in ("ws", "wss"):
            return await route.continue_()
        # Chromium follows redirects internally without asking us, so fetch without following and judge each hop.
        try:
            resp = await route.fetch(max_redirects=0)
        except Exception:
            return await route.abort()
        location = resp.headers.get("location")
        if 300 <= resp.status < 400 and location:
            target = urljoin(url, location)
            t_host = host_of(target)
            if urlsplit(target).scheme not in ("http", "https") or not await self.host_allowed(t_host):
                log.info("Blocked redirect to %s", target[:120])
                return await route.abort()
            if is_main_nav and t_host not in self.approved_hosts:
                self.blocked_navigations.append(t_host)
                log.info("Blocked redirect to unapproved host %s", t_host)
                return await route.abort()
        await route.fulfill(response=resp)

    # -- lifecycle ---------------------------------------------------------------------------------

    def _alive(self) -> bool:
        try:
            return self._browser is not None and self._browser.is_connected() and self._page is not None and not self._page.is_closed()
        except Exception:
            return False

    async def page(self):
        """The current page, launching (or relaunching after a crash) the browser if needed."""
        async with self._lock:
            self._last_used = time.monotonic()
            if self._alive():
                return self._page
            await self._shutdown_locked()
            try:
                from playwright.async_api import async_playwright
            except ImportError:
                raise ToolError(INSTALL_HINT) from None
            try:
                self._pw = await async_playwright().start()
                self._browser = await self._pw.chromium.launch(headless=self.settings.browser_headless)
            except Exception as e:
                await self._shutdown_locked()
                msg = str(e)
                if "Executable doesn't exist" in msg or "playwright install" in msg:
                    raise ToolError(INSTALL_HINT) from None
                raise ToolError(f"Could not start the browser: {msg.splitlines()[0][:200]}") from None
            self._context = await self._browser.new_context(
                viewport={"width": 1280, "height": 800}, accept_downloads=False, service_workers="block", permissions=[],
            )
            self._page = await self._context.new_page()
            await self._context.route("**/*", self._route)
            self._page.set_default_timeout(15000)
            if self._reaper is None or self._reaper.done():
                self._reaper = asyncio.create_task(self._reap_idle())
            return self._page

    async def _reap_idle(self) -> None:
        while True:
            await asyncio.sleep(15)
            if self._browser is None:
                return
            if time.monotonic() - self._last_used > self.settings.browser_idle_s:
                log.info("Closing idle browser")
                await self.close()
                return

    async def _shutdown_locked(self) -> None:
        for closer in (
            getattr(self._context, "close", None), getattr(self._browser, "close", None), getattr(self._pw, "stop", None),
        ):
            if closer:
                try:
                    await asyncio.wait_for(closer(), 5)
                except Exception:
                    pass
        self._pw = self._browser = self._context = self._page = None

    async def close(self) -> None:
        async with self._lock:
            await self._shutdown_locked()
            self.approved_hosts.clear()  # approvals end with the session
            self.blocked_navigations.clear()

    @property
    def active(self) -> bool:
        return self._alive()
