"""Scheduled task engine — runs agent prompts on a timer (interval / daily / once).

The scheduler lives as a background asyncio task inside the FastAPI lifespan.
It persists state in the ``scheduled_tasks`` and ``notifications`` tables.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, DateTime, Integer, String, Text, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from .models import Base, UTCDateTime, utcnow

if TYPE_CHECKING:
    from .agent import AgentService

log = logging.getLogger("zayona.scheduler")

# ---------------------------------------------------------------------------
# ORM models
# ---------------------------------------------------------------------------


class ScheduledTask(Base):
    __tablename__ = "scheduled_tasks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    skill_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    schedule_type: Mapped[str] = mapped_column(String(16), nullable=False)  # interval|daily|once
    interval_s: Mapped[int | None] = mapped_column(Integer, nullable=True)
    time_of_day: Mapped[str | None] = mapped_column(String(5), nullable=True)  # "HH:MM"
    run_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    next_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    last_result: Mapped[str | None] = mapped_column(Text, nullable=True)
    run_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False, default="")
    read: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow, index=True)


# ---------------------------------------------------------------------------
# Schedule helpers
# ---------------------------------------------------------------------------


def _next_run(task: ScheduledTask, now: datetime) -> datetime | None:
    """Compute the next UTC datetime this task should fire."""
    if task.schedule_type == "interval":
        secs = task.interval_s or 3600
        base = task.last_run_at or now
        return base + timedelta(seconds=secs)
    if task.schedule_type == "daily":
        tod = task.time_of_day or "09:00"
        hh, mm = int(tod[:2]), int(tod[3:5])
        candidate = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if candidate <= now:
            candidate += timedelta(days=1)
        return candidate
    if task.schedule_type == "once":
        return task.run_at  # may already be in the past → fires once then never again
    return None


# ---------------------------------------------------------------------------
# Task store
# ---------------------------------------------------------------------------


class TaskStore:
    """CRUD for scheduled tasks and notifications."""

    def __init__(self, engine) -> None:
        self._engine = engine

    def _session(self) -> Session:
        from sqlalchemy.orm import Session as _Session
        return _Session(self._engine)

    # ---- scheduled tasks ---------------------------------------------------

    def create_task(
        self,
        *,
        name: str,
        prompt: str,
        schedule_type: str,
        skill_id: str | None = None,
        model: str | None = None,
        interval_s: int | None = None,
        time_of_day: str | None = None,
        run_at: datetime | None = None,
        enabled: bool = True,
    ) -> ScheduledTask:
        if schedule_type not in ("interval", "daily", "once"):
            raise ValueError(f"schedule_type must be interval/daily/once, got {schedule_type!r}")
        if schedule_type == "interval" and not interval_s:
            raise ValueError("interval_s is required for interval tasks")
        if schedule_type == "daily" and not time_of_day:
            raise ValueError("time_of_day (HH:MM) is required for daily tasks")
        if schedule_type == "once" and not run_at:
            raise ValueError("run_at is required for once tasks")
        now = utcnow()
        with self._session() as s:
            t = ScheduledTask(
                name=name,
                prompt=prompt,
                skill_id=skill_id,
                model=model,
                schedule_type=schedule_type,
                interval_s=interval_s,
                time_of_day=time_of_day,
                run_at=run_at,
                enabled=enabled,
            )
            t.next_run_at = _next_run(t, now)
            s.add(t)
            s.commit()
            s.refresh(t)
            return t

    def list_tasks(self, *, enabled_only: bool = False) -> list[ScheduledTask]:
        with self._session() as s:
            q = select(ScheduledTask).order_by(ScheduledTask.name)
            if enabled_only:
                q = q.where(ScheduledTask.enabled.is_(True))
            return s.execute(q).scalars().all()

    def get_task(self, task_id: str) -> ScheduledTask:
        with self._session() as s:
            t = s.get(ScheduledTask, task_id)
            if t is None:
                raise KeyError(f"Task not found: {task_id}")
            return t

    def update_task(self, task_id: str, **fields) -> ScheduledTask:
        allowed = {"name", "prompt", "skill_id", "model", "schedule_type", "interval_s",
                   "time_of_day", "run_at", "enabled"}
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"Unknown fields: {bad}")
        with self._session() as s:
            t = s.get(ScheduledTask, task_id)
            if t is None:
                raise KeyError(f"Task not found: {task_id}")
            for k, v in fields.items():
                setattr(t, k, v)
            t.updated_at = utcnow()
            t.next_run_at = _next_run(t, utcnow())
            s.commit()
            s.refresh(t)
            return t

    def delete_task(self, task_id: str) -> None:
        with self._session() as s:
            t = s.get(ScheduledTask, task_id)
            if t is None:
                raise KeyError(f"Task not found: {task_id}")
            s.delete(t)
            s.commit()

    def _record_run(self, task_id: str, status: str, result: str) -> None:
        now = utcnow()
        with self._session() as s:
            t = s.get(ScheduledTask, task_id)
            if t is None:
                return
            t.last_run_at = now
            t.last_status = status
            t.last_result = result[:500] if result else ""
            t.run_count = (t.run_count or 0) + 1
            if t.schedule_type == "once":
                t.enabled = False
                t.next_run_at = None
            else:
                t.next_run_at = _next_run(t, now)
            t.updated_at = now
            s.commit()

    # ---- notifications -----------------------------------------------------

    def add_notification(self, kind: str, title: str, body: str = "") -> Notification:
        with self._session() as s:
            n = Notification(kind=kind, title=title, body=body)
            s.add(n)
            s.commit()
            s.refresh(n)
            return n

    def list_notifications(self, *, limit: int = 50, unread_only: bool = False) -> list[Notification]:
        with self._session() as s:
            q = select(Notification).order_by(Notification.created_at.desc()).limit(limit)
            if unread_only:
                q = q.where(Notification.read.is_(False))
            return s.execute(q).scalars().all()

    def mark_read(self, notification_id: int) -> None:
        with self._session() as s:
            n = s.get(Notification, notification_id)
            if n:
                n.read = True
                s.commit()

    def mark_all_read(self) -> int:
        from sqlalchemy import update
        with self._session() as s:
            result = s.execute(
                update(Notification).where(Notification.read.is_(False)).values(read=True)
            )
            s.commit()
            return result.rowcount


# ---------------------------------------------------------------------------
# Scheduler loop
# ---------------------------------------------------------------------------


class Scheduler:
    """Background asyncio loop that fires scheduled tasks."""

    TICK_S = 15  # how often to check for due tasks

    def __init__(self, store: TaskStore, agent: "AgentService", session_factory) -> None:
        self._store = store
        self._agent = agent
        self._sf = session_factory
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="zayona-scheduler")

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _loop(self) -> None:
        log.info("Scheduler started (tick every %ds)", self.TICK_S)
        while True:
            try:
                await self._tick()
            except Exception:
                log.exception("Scheduler tick error")
            await asyncio.sleep(self.TICK_S)

    async def _tick(self) -> None:
        now = utcnow()
        tasks = self._store.list_tasks(enabled_only=True)
        for t in tasks:
            if t.next_run_at and t.next_run_at <= now:
                asyncio.create_task(self._run_task(t), name=f"sched-{t.id[:8]}")

    async def _run_task(self, task: ScheduledTask) -> None:
        log.info("Scheduler firing task %r (%s)", task.name, task.id[:8])
        try:
            # Create a fresh conversation for each scheduled run.
            from .repository import ConversationRepo
            with self._sf() as s:
                repo = ConversationRepo(s)
                conv = repo.create(title=f"[Scheduled] {task.name}", model=task.model)
                cid = conv.id

            prompt = task.prompt
            if task.skill_id:
                try:
                    from .skills import SkillStore
                    sk_store: SkillStore = getattr(self._agent, "skills", None)
                    sk = sk_store.get(task.skill_id) if sk_store else None
                    if sk:
                        prompt = f"{sk.prompt}\n\n{task.prompt}" if task.prompt.strip() else sk.prompt
                except Exception:
                    log.warning("Could not load skill %s for scheduled task %r", task.skill_id, task.name)

            gen = await self._agent.chat.prepare(cid, prompt, model=task.model, think=None)

            output_lines: list[str] = []
            error_msg: str | None = None

            async def _collect():
                async for ev in self._agent.run(gen):
                    t = ev.get("type")
                    if t == "token":
                        output_lines.append(ev.get("text", ""))
                    elif t == "error":
                        nonlocal error_msg
                        error_msg = ev.get("message", "error")

            await asyncio.wait_for(_collect(), timeout=300)
            if error_msg:
                result, status = error_msg, "failed"
            else:
                result = "".join(output_lines)[:300] or "(no output)"
                status = "completed"
            log.info("Scheduled task %r finished: status=%s", task.name, status)
        except asyncio.TimeoutError:
            result = "Timed out after 5 minutes"
            status = "failed"
            log.warning("Scheduled task %r timed out", task.name)
        except Exception as exc:
            result = str(exc)[:200]
            status = "failed"
            log.error("Scheduled task %r failed: %s", task.name, exc)

        self._store._record_run(task.id, status, result)
        kind = "task_run" if status == "completed" else "task_error"
        self._store.add_notification(
            kind=kind,
            title=f"{'✓' if status == 'completed' else '✗'} {task.name}",
            body=result or status,
        )
