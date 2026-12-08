"""REST API for skills and scheduled tasks."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .skills import Skill, SkillStore
from .scheduler import Notification, ScheduledTask, TaskStore

router = APIRouter()


# ---------------------------------------------------------------------------
# Dependency helpers
# ---------------------------------------------------------------------------


def _skills(request: Request) -> SkillStore:
    return request.app.state.skills


def _tasks(request: Request) -> TaskStore:
    return request.app.state.task_store


# ---------------------------------------------------------------------------
# Pydantic schemas
# ---------------------------------------------------------------------------


class SkillIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    prompt: str = Field(..., min_length=1)
    description: str = ""
    system_prompt: str | None = None
    tools: list[str] = []


class SkillOut(BaseModel):
    id: str
    name: str
    description: str
    prompt: str
    system_prompt: str | None
    tools: list[str]
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_orm(cls, sk: Skill) -> "SkillOut":
        return cls(
            id=sk.id,
            name=sk.name,
            description=sk.description,
            prompt=sk.prompt,
            system_prompt=sk.system_prompt,
            tools=sk.tools,
            created_at=sk.created_at,
            updated_at=sk.updated_at,
        )


class SkillPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    prompt: str | None = Field(None, min_length=1)
    description: str | None = None
    system_prompt: str | None = None
    tools: list[str] | None = None


class TaskIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    prompt: str = Field(..., min_length=1)
    schedule_type: str  # interval | daily | once
    skill_id: str | None = None
    model: str | None = None
    interval_s: int | None = None
    time_of_day: str | None = None  # "HH:MM"
    run_at: datetime | None = None
    enabled: bool = True


class TaskOut(BaseModel):
    id: str
    name: str
    prompt: str
    schedule_type: str
    skill_id: str | None
    model: str | None
    interval_s: int | None
    time_of_day: str | None
    run_at: datetime | None
    enabled: bool
    last_run_at: datetime | None
    next_run_at: datetime | None
    last_status: str | None
    last_result: str | None
    run_count: int
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_orm(cls, t: ScheduledTask) -> "TaskOut":
        return cls(
            id=t.id,
            name=t.name,
            prompt=t.prompt,
            schedule_type=t.schedule_type,
            skill_id=t.skill_id,
            model=t.model,
            interval_s=t.interval_s,
            time_of_day=t.time_of_day,
            run_at=t.run_at,
            enabled=t.enabled,
            last_run_at=t.last_run_at,
            next_run_at=t.next_run_at,
            last_status=t.last_status,
            last_result=t.last_result,
            run_count=t.run_count,
            created_at=t.created_at,
            updated_at=t.updated_at,
        )


class TaskPatch(BaseModel):
    name: str | None = None
    prompt: str | None = None
    schedule_type: str | None = None
    skill_id: str | None = None
    model: str | None = None
    interval_s: int | None = None
    time_of_day: str | None = None
    run_at: datetime | None = None
    enabled: bool | None = None


class NotificationOut(BaseModel):
    id: int
    kind: str
    title: str
    body: str
    read: bool
    created_at: datetime

    @classmethod
    def from_orm(cls, n: Notification) -> "NotificationOut":
        return cls(id=n.id, kind=n.kind, title=n.title, body=n.body,
                   read=n.read, created_at=n.created_at)


# ---------------------------------------------------------------------------
# Skills endpoints
# ---------------------------------------------------------------------------


@router.get("/skills", response_model=list[SkillOut])
async def list_skills(store: Annotated[SkillStore, Depends(_skills)]):
    return [SkillOut.from_orm(s) for s in store.list()]


@router.post("/skills", response_model=SkillOut, status_code=201)
async def create_skill(body: SkillIn, store: Annotated[SkillStore, Depends(_skills)]):
    try:
        sk = store.create(
            name=body.name,
            prompt=body.prompt,
            description=body.description,
            system_prompt=body.system_prompt,
            tools=body.tools,
        )
    except ValueError as e:
        raise HTTPException(422, str(e))
    return SkillOut.from_orm(sk)


@router.get("/skills/{skill_id}", response_model=SkillOut)
async def get_skill(skill_id: str, store: Annotated[SkillStore, Depends(_skills)]):
    try:
        return SkillOut.from_orm(store.get(skill_id))
    except KeyError:
        raise HTTPException(404, f"Skill not found: {skill_id}")


@router.patch("/skills/{skill_id}", response_model=SkillOut)
async def patch_skill(skill_id: str, body: SkillPatch, store: Annotated[SkillStore, Depends(_skills)]):
    updates = body.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(422, "No fields to update")
    try:
        return SkillOut.from_orm(store.update(skill_id, **updates))
    except KeyError:
        raise HTTPException(404, f"Skill not found: {skill_id}")
    except ValueError as e:
        raise HTTPException(422, str(e))


@router.delete("/skills/{skill_id}", status_code=204)
async def delete_skill(skill_id: str, store: Annotated[SkillStore, Depends(_skills)]):
    try:
        store.delete(skill_id)
    except KeyError:
        raise HTTPException(404, f"Skill not found: {skill_id}")


# ---------------------------------------------------------------------------
# Scheduled tasks endpoints
# ---------------------------------------------------------------------------


@router.get("/tasks", response_model=list[TaskOut])
async def list_tasks(store: Annotated[TaskStore, Depends(_tasks)]):
    return [TaskOut.from_orm(t) for t in store.list_tasks()]


@router.post("/tasks", response_model=TaskOut, status_code=201)
async def create_task(body: TaskIn, store: Annotated[TaskStore, Depends(_tasks)]):
    try:
        t = store.create_task(
            name=body.name,
            prompt=body.prompt,
            schedule_type=body.schedule_type,
            skill_id=body.skill_id,
            model=body.model,
            interval_s=body.interval_s,
            time_of_day=body.time_of_day,
            run_at=body.run_at,
            enabled=body.enabled,
        )
    except ValueError as e:
        raise HTTPException(422, str(e))
    return TaskOut.from_orm(t)


@router.get("/tasks/{task_id}", response_model=TaskOut)
async def get_task(task_id: str, store: Annotated[TaskStore, Depends(_tasks)]):
    try:
        return TaskOut.from_orm(store.get_task(task_id))
    except KeyError:
        raise HTTPException(404, f"Task not found: {task_id}")


@router.patch("/tasks/{task_id}", response_model=TaskOut)
async def patch_task(task_id: str, body: TaskPatch, store: Annotated[TaskStore, Depends(_tasks)]):
    updates = body.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(422, "No fields to update")
    try:
        return TaskOut.from_orm(store.update_task(task_id, **updates))
    except KeyError:
        raise HTTPException(404, f"Task not found: {task_id}")
    except ValueError as e:
        raise HTTPException(422, str(e))


@router.delete("/tasks/{task_id}", status_code=204)
async def delete_task(task_id: str, store: Annotated[TaskStore, Depends(_tasks)]):
    try:
        store.delete_task(task_id)
    except KeyError:
        raise HTTPException(404, f"Task not found: {task_id}")


# ---------------------------------------------------------------------------
# Notifications endpoints
# ---------------------------------------------------------------------------


@router.get("/notifications", response_model=list[NotificationOut])
async def list_notifications(
    store: Annotated[TaskStore, Depends(_tasks)],
    unread_only: bool = False,
    limit: int = 50,
):
    return [NotificationOut.from_orm(n) for n in store.list_notifications(limit=limit, unread_only=unread_only)]


@router.post("/notifications/{notification_id}/read", status_code=204)
async def mark_notification_read(notification_id: int, store: Annotated[TaskStore, Depends(_tasks)]):
    store.mark_read(notification_id)


@router.post("/notifications/read-all", status_code=204)
async def mark_all_notifications_read(store: Annotated[TaskStore, Depends(_tasks)]):
    store.mark_all_read()
