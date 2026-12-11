"""Tests for the read-only /browser/sessions REST endpoint (dashboard Browser page)."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from test_browser import needs_browser
from zayona.app import create_app
from zayona.browser import playwright_available
from zayona.config import Settings


def make_settings(tmp_path, **kw) -> Settings:
    return Settings(data_dir=tmp_path, _env_file=None, ollama_url="http://127.0.0.1:1", ollama_timeout_s=0.2, **kw)


# ---- browser automation unavailable (no Playwright, or disabled in settings) ------------------


def test_sessions_reports_unavailable_without_playwright(tmp_path, monkeypatch):
    import zayona.app as app_mod

    monkeypatch.setattr(app_mod, "playwright_available", lambda: False)
    with TestClient(create_app(make_settings(tmp_path))) as c:
        r = c.get("/browser/sessions")
        assert r.status_code == 200
        body = r.json()
        assert body["available"] is False
        assert body["sessions"] == []
        assert body["unavailable_reason"]


def test_sessions_reports_unavailable_when_disabled_in_settings(tmp_path):
    with TestClient(create_app(make_settings(tmp_path, browser_enabled=False))) as c:
        r = c.get("/browser/sessions")
        assert r.status_code == 200
        body = r.json()
        assert body["available"] is False
        assert body["sessions"] == []
        assert body["unavailable_reason"]


@pytest.mark.skipif(not playwright_available(), reason="Playwright not installed")
def test_sessions_empty_when_browser_enabled_but_no_page_opened_yet(tmp_path):
    with TestClient(create_app(make_settings(tmp_path, browser_headless=True))) as c:
        r = c.get("/browser/sessions")
        assert r.status_code == 200
        body = r.json()
        assert body["available"] is True
        assert body["sessions"] == []  # BrowserManager launches lazily; no page has been opened


# ---- with a real page open (same skip pattern as test_browser.py) -----------------------------


@needs_browser
async def test_sessions_reports_the_single_open_page(tmp_path):
    # Async end-to-end (app lifespan + BrowserManager + HTTP call) on ONE event loop: a sync
    # TestClient runs its lifespan on its own loop, so mixing it with awaited BrowserManager
    # calls here would deadlock on BrowserManager's internal asyncio.Lock.
    app = create_app(make_settings(tmp_path, browser_headless=True, browser_allow_local=True))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as ac:
        async with app.router.lifespan_context(app):
            mgr = app.state.browser
            assert mgr is not None

            page = await mgr.page()
            mgr.approved_hosts.add("example.test")
            await page.goto("data:text/html,<title>Hi</title><body>hello</body>", wait_until="domcontentloaded")

            r = await ac.get("/browser/sessions")
            assert r.status_code == 200
            body = r.json()
            assert body["available"] is True
            assert len(body["sessions"]) == 1
            sess = body["sessions"][0]
            assert sess["status"] == "active"
            assert sess["title"] == "Hi"
            assert sess["url"].startswith("data:")

            await mgr.close()
            r2 = await ac.get("/browser/sessions")
            assert r2.json()["sessions"] == []
