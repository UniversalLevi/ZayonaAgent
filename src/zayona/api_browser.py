"""Read-only REST API for the dashboard's Browser page.

Honest limitation: `BrowserManager` manages at most ONE browser page/context at a time (a single
Chromium page launched lazily and reaped when idle; see `browser.py`). There is no concept of
multiple sessions and no history of past ones, so this API can only ever report a list of 0 or 1
"sessions" -- the current page, if one is open. It does not invent multi-session or history support.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel

from .browser import BrowserManager, playwright_available

router = APIRouter()


class BrowserSessionOut(BaseModel):
    url: str
    title: str | None = None
    status: str  # "active" (page open and alive) or "closed" (navigated to about:blank, closed, or crashed)
    approved_hosts: list[str]


class BrowserSessionsOut(BaseModel):
    available: bool  # Playwright installed AND browser automation enabled in settings
    unavailable_reason: str | None = None
    sessions: list[BrowserSessionOut]  # at most one entry: BrowserManager tracks a single page


def _mgr(request: Request) -> BrowserManager | None:
    return getattr(request.app.state, "browser", None)


@router.get("/browser/sessions", response_model=BrowserSessionsOut)
async def browser_sessions(request: Request):
    mgr = _mgr(request)
    if mgr is None:
        reason = (
            "Browser automation is disabled in settings (browser_enabled=false)."
            if playwright_available()
            else "Playwright is not installed."
        )
        return BrowserSessionsOut(available=False, unavailable_reason=reason, sessions=[])

    if not mgr.active:
        return BrowserSessionsOut(available=True, sessions=[])

    page = mgr._page  # the one page BrowserManager tracks; `.active` above already confirmed it is alive
    try:
        url = page.url
        title = await page.title()
    except Exception:
        # The page died between the `.active` check and here (e.g. the window was just closed).
        return BrowserSessionsOut(available=True, sessions=[])

    status = "active" if url not in ("about:blank", "") else "closed"
    return BrowserSessionsOut(
        available=True,
        sessions=[BrowserSessionOut(url=url, title=title or None, status=status, approved_hosts=sorted(mgr.approved_hosts))],
    )
