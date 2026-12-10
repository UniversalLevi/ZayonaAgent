"""REST API for operability: environment checks, backups, and autostart.

Restoring a backup is deliberately NOT exposed here: it replaces the live database
out from under the very process serving this API, which only the CLI (`zayona
restore`) can do safely, since it stops the backend first as a separate step. The
dashboard links to that command instead of attempting it over HTTP.
"""

from __future__ import annotations

import asyncio
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from . import autostart as autostart_mod
from .backuprestore import create_backup, list_backups
from .config import Settings
from .doctor import FAIL, WARN, run_checks_in_process

router = APIRouter()


def _settings(request: Request) -> Settings:
    return request.app.state.settings


# ---------------------------------------------------------------------------
# Doctor
# ---------------------------------------------------------------------------


class CheckOut(BaseModel):
    status: str
    name: str
    detail: str
    hint: str = ""


class DoctorOut(BaseModel):
    worst: str
    checks: list[CheckOut]


@router.get("/system/doctor", response_model=DoctorOut)
async def doctor(request: Request):
    checks = await asyncio.to_thread(run_checks_in_process, _settings(request))
    worst = "ok"
    for c in checks:
        if c.status == FAIL:
            worst = FAIL
        elif c.status == WARN and worst != FAIL:
            worst = WARN
    return DoctorOut(worst=worst, checks=[CheckOut(status=c.status, name=c.name, detail=c.detail, hint=c.hint) for c in checks])


# ---------------------------------------------------------------------------
# Backups
# ---------------------------------------------------------------------------


class BackupOut(BaseModel):
    name: str
    size_bytes: int
    created_at: datetime


def _backup_info(path) -> BackupOut:
    st = path.stat()
    return BackupOut(name=path.name, size_bytes=st.st_size, created_at=datetime.fromtimestamp(st.st_mtime))


@router.get("/system/backups", response_model=list[BackupOut])
async def backups(request: Request):
    paths = await asyncio.to_thread(list_backups, _settings(request))
    return [_backup_info(p) for p in paths]


@router.post("/system/backups", response_model=BackupOut, status_code=201)
async def create_backup_route(request: Request):
    settings = _settings(request)
    path = await asyncio.to_thread(create_backup, settings)
    return _backup_info(path)


# ---------------------------------------------------------------------------
# Autostart
# ---------------------------------------------------------------------------


class AutostartOut(BaseModel):
    supported: bool
    status: str | None = None
    message: str | None = None


@router.get("/system/autostart", response_model=AutostartOut)
async def autostart_status(request: Request):
    _settings(request)  # ensures app.state wiring is present
    try:
        status = await asyncio.to_thread(autostart_mod.status)
        return AutostartOut(supported=True, status=status)
    except autostart_mod.AutostartUnsupported as e:
        return AutostartOut(supported=False, message=str(e))


@router.post("/system/autostart/enable", response_model=AutostartOut)
async def autostart_enable(request: Request):
    _settings(request)
    try:
        message = await asyncio.to_thread(autostart_mod.enable)
    except autostart_mod.AutostartUnsupported as e:
        return AutostartOut(supported=False, message=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e)) from None
    return AutostartOut(supported=True, status="enabled", message=message)


@router.post("/system/autostart/disable", response_model=AutostartOut)
async def autostart_disable(request: Request):
    _settings(request)
    try:
        message = await asyncio.to_thread(autostart_mod.disable)
    except autostart_mod.AutostartUnsupported as e:
        return AutostartOut(supported=False, message=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e)) from None
    status = await asyncio.to_thread(autostart_mod.status)
    return AutostartOut(supported=True, status=status, message=message)
