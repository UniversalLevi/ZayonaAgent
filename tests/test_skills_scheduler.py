"""Tests for Phase 10: skills (reusable prompt templates) and scheduled tasks."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from zayona.skills import SkillStore
from zayona.scheduler import TaskStore, _next_run, ScheduledTask


# ---- fixtures -------------------------------------------------------------------------------


@pytest.fixture
def engine(tmp_path):
    from zayona.db import init_database
    from zayona.config import Settings

    s = Settings(data_dir=str(tmp_path), secret_key="test" * 8)
    return init_database(s)


@pytest.fixture
def skills(engine):
    return SkillStore(engine)


@pytest.fixture
def tasks(engine):
    return TaskStore(engine)


# ---- SkillStore CRUD --------------------------------------------------------------------------


def test_create_and_get_skill(skills):
    sk = skills.create(name="daily-standup", prompt="Summarize yesterday's commits.", description="Standup helper")
    assert sk.name == "daily-standup"
    got = skills.get(sk.id)
    assert got.prompt == "Summarize yesterday's commits."


def test_get_by_name(skills):
    skills.create(name="greet", prompt="Say hello warmly.")
    sk = skills.get_by_name("greet")
    assert sk is not None
    assert sk.prompt == "Say hello warmly."


def test_get_by_name_missing(skills):
    assert skills.get_by_name("ghost") is None


def test_duplicate_name_rejected(skills):
    skills.create(name="dup", prompt="one")
    with pytest.raises(Exception):
        skills.create(name="dup", prompt="two")


def test_blank_name_rejected(skills):
    with pytest.raises(ValueError):
        skills.create(name="  ", prompt="x")


def test_blank_prompt_rejected(skills):
    with pytest.raises(ValueError):
        skills.create(name="x", prompt="   ")


def test_list_skills(skills):
    skills.create(name="a", prompt="a-prompt")
    skills.create(name="b", prompt="b-prompt")
    names = [s.name for s in skills.list()]
    assert names == sorted(names)
    assert "a" in names and "b" in names


def test_update_skill(skills):
    sk = skills.create(name="x", prompt="orig")
    updated = skills.update(sk.id, prompt="new prompt", tools=["read_file"])
    assert updated.prompt == "new prompt"
    assert updated.tools == ["read_file"]


def test_update_unknown_field_rejected(skills):
    sk = skills.create(name="x", prompt="orig")
    with pytest.raises(ValueError):
        skills.update(sk.id, bogus="nope")


def test_update_missing_skill_raises(skills):
    with pytest.raises(KeyError):
        skills.update("no-such-id", prompt="x")


def test_delete_skill(skills):
    sk = skills.create(name="gone", prompt="x")
    skills.delete(sk.id)
    with pytest.raises(KeyError):
        skills.get(sk.id)


def test_delete_missing_raises(skills):
    with pytest.raises(KeyError):
        skills.delete("no-such-id")


def test_tools_json_roundtrip(skills):
    sk = skills.create(name="t", prompt="p", tools=["read_file", "list_files"])
    got = skills.get(sk.id)
    assert got.tools == ["read_file", "list_files"]


# ---- scheduler: _next_run computation ----------------------------------------------------------


def _mk(schedule_type, **kw) -> ScheduledTask:
    t = ScheduledTask(name="t", prompt="p", schedule_type=schedule_type, **kw)
    return t


def test_next_run_interval_first_time():
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    t = _mk("interval", interval_s=3600)
    nxt = _next_run(t, now)
    assert nxt == now + timedelta(seconds=3600)


def test_next_run_interval_after_last_run():
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    last = datetime(2026, 1, 1, 11, 0, tzinfo=timezone.utc)
    t = _mk("interval", interval_s=3600)
    t.last_run_at = last
    nxt = _next_run(t, now)
    assert nxt == last + timedelta(seconds=3600)


def test_next_run_daily_today_if_not_passed():
    now = datetime(2026, 1, 1, 8, 0, tzinfo=timezone.utc)
    t = _mk("daily", time_of_day="09:00")
    nxt = _next_run(t, now)
    assert nxt == datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc)


def test_next_run_daily_tomorrow_if_passed():
    now = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)
    t = _mk("daily", time_of_day="09:00")
    nxt = _next_run(t, now)
    assert nxt == datetime(2026, 1, 2, 9, 0, tzinfo=timezone.utc)


def test_next_run_once_returns_run_at():
    now = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)
    run_at = datetime(2026, 1, 5, 0, 0, tzinfo=timezone.utc)
    t = _mk("once", run_at=run_at)
    assert _next_run(t, now) == run_at


# ---- TaskStore CRUD ---------------------------------------------------------------------------


def test_create_interval_task(tasks):
    t = tasks.create_task(name="poll", prompt="check status", schedule_type="interval", interval_s=60)
    assert t.schedule_type == "interval"
    assert t.next_run_at is not None


def test_create_daily_task(tasks):
    t = tasks.create_task(name="morning", prompt="brief me", schedule_type="daily", time_of_day="09:00")
    assert t.time_of_day == "09:00"
    assert t.next_run_at is not None


def test_create_once_task(tasks):
    run_at = datetime.now(timezone.utc) + timedelta(days=1)
    t = tasks.create_task(name="reminder", prompt="remind me", schedule_type="once", run_at=run_at)
    assert t.next_run_at == run_at


def test_create_task_missing_required_field_raises(tasks):
    with pytest.raises(ValueError):
        tasks.create_task(name="bad", prompt="x", schedule_type="interval")  # no interval_s
    with pytest.raises(ValueError):
        tasks.create_task(name="bad2", prompt="x", schedule_type="daily")  # no time_of_day
    with pytest.raises(ValueError):
        tasks.create_task(name="bad3", prompt="x", schedule_type="once")  # no run_at


def test_create_task_bad_schedule_type_raises(tasks):
    with pytest.raises(ValueError):
        tasks.create_task(name="bad", prompt="x", schedule_type="weekly")


def test_list_tasks(tasks):
    tasks.create_task(name="a", prompt="x", schedule_type="interval", interval_s=10)
    tasks.create_task(name="b", prompt="y", schedule_type="interval", interval_s=10, enabled=False)
    all_tasks = tasks.list_tasks()
    assert len(all_tasks) == 2
    enabled_only = tasks.list_tasks(enabled_only=True)
    assert len(enabled_only) == 1
    assert enabled_only[0].name == "a"


def test_get_task(tasks):
    t = tasks.create_task(name="a", prompt="x", schedule_type="interval", interval_s=10)
    got = tasks.get_task(t.id)
    assert got.name == "a"


def test_get_missing_task_raises(tasks):
    with pytest.raises(KeyError):
        tasks.get_task("ghost")


def test_update_task(tasks):
    t = tasks.create_task(name="a", prompt="x", schedule_type="interval", interval_s=10)
    updated = tasks.update_task(t.id, enabled=False, prompt="new prompt")
    assert updated.enabled is False
    assert updated.prompt == "new prompt"


def test_delete_task(tasks):
    t = tasks.create_task(name="a", prompt="x", schedule_type="interval", interval_s=10)
    tasks.delete_task(t.id)
    with pytest.raises(KeyError):
        tasks.get_task(t.id)


def test_record_run_interval_reschedules(tasks):
    t = tasks.create_task(name="a", prompt="x", schedule_type="interval", interval_s=60)
    tasks._record_run(t.id, "completed", "did the thing")
    got = tasks.get_task(t.id)
    assert got.last_status == "completed"
    assert got.run_count == 1
    assert got.next_run_at is not None


def test_record_run_once_disables_task(tasks):
    run_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    t = tasks.create_task(name="a", prompt="x", schedule_type="once", run_at=run_at)
    tasks._record_run(t.id, "completed", "done")
    got = tasks.get_task(t.id)
    assert got.enabled is False
    assert got.next_run_at is None


# ---- Notifications ----------------------------------------------------------------------------


def test_add_and_list_notifications(tasks):
    tasks.add_notification("task_run", "Task ran", "all good")
    notes = tasks.list_notifications()
    assert len(notes) == 1
    assert notes[0].title == "Task ran"


def test_unread_only_filter(tasks):
    tasks.add_notification("info", "one")
    n2 = tasks.add_notification("info", "two")
    tasks.mark_read(n2.id)
    unread = tasks.list_notifications(unread_only=True)
    assert len(unread) == 1
    assert unread[0].title == "one"


def test_mark_all_read(tasks):
    tasks.add_notification("info", "one")
    tasks.add_notification("info", "two")
    count = tasks.mark_all_read()
    assert count == 2
    assert tasks.list_notifications(unread_only=True) == []


# ---- API endpoints -----------------------------------------------------------------------------


@pytest.fixture
def client(tmp_path):
    from fastapi.testclient import TestClient
    from zayona.app import create_app
    from zayona.config import Settings

    s = Settings(data_dir=str(tmp_path), secret_key="test" * 8, default_model="x",
                 ollama_url="http://127.0.0.1:1", ollama_timeout_s=0.2)
    app = create_app(s)
    with TestClient(app) as c:
        yield c


def test_api_create_and_get_skill(client):
    r = client.post("/skills", json={"name": "greeter", "prompt": "Say hi"})
    assert r.status_code == 201
    sid = r.json()["id"]
    r2 = client.get(f"/skills/{sid}")
    assert r2.status_code == 200
    assert r2.json()["name"] == "greeter"


def test_api_list_skills(client):
    client.post("/skills", json={"name": "a", "prompt": "x"})
    client.post("/skills", json={"name": "b", "prompt": "y"})
    r = client.get("/skills")
    assert r.status_code == 200
    names = [s["name"] for s in r.json()]
    assert "a" in names and "b" in names


def test_api_patch_skill(client):
    r = client.post("/skills", json={"name": "a", "prompt": "x"})
    sid = r.json()["id"]
    r2 = client.patch(f"/skills/{sid}", json={"prompt": "new"})
    assert r2.status_code == 200
    assert r2.json()["prompt"] == "new"


def test_api_delete_skill(client):
    r = client.post("/skills", json={"name": "a", "prompt": "x"})
    sid = r.json()["id"]
    r2 = client.delete(f"/skills/{sid}")
    assert r2.status_code == 204
    assert client.get(f"/skills/{sid}").status_code == 404


def test_api_create_skill_duplicate_name_422(client):
    client.post("/skills", json={"name": "dup", "prompt": "x"})
    r = client.post("/skills", json={"name": "dup", "prompt": "y"})
    assert r.status_code == 422


def test_api_create_and_list_tasks(client):
    r = client.post("/tasks", json={
        "name": "poll", "prompt": "check", "schedule_type": "interval", "interval_s": 60,
    })
    assert r.status_code == 201
    r2 = client.get("/tasks")
    assert len(r2.json()) == 1


def test_api_create_task_bad_schedule_422(client):
    r = client.post("/tasks", json={"name": "bad", "prompt": "x", "schedule_type": "weekly"})
    assert r.status_code == 422


def test_api_patch_task(client):
    r = client.post("/tasks", json={
        "name": "poll", "prompt": "check", "schedule_type": "interval", "interval_s": 60,
    })
    tid = r.json()["id"]
    r2 = client.patch(f"/tasks/{tid}", json={"enabled": False})
    assert r2.status_code == 200
    assert r2.json()["enabled"] is False


def test_api_delete_task(client):
    r = client.post("/tasks", json={
        "name": "poll", "prompt": "check", "schedule_type": "interval", "interval_s": 60,
    })
    tid = r.json()["id"]
    assert client.delete(f"/tasks/{tid}").status_code == 204
    assert client.get(f"/tasks/{tid}").status_code == 404


def test_api_notifications_flow(client):
    assert client.get("/notifications").json() == []
    # trigger one via the task store directly (app.state is reachable through client's app)
    # simplest: just check list endpoint shape is correct with no data
    r = client.get("/notifications?unread_only=true")
    assert r.status_code == 200
    assert r.json() == []


# ---- tool registration & agent integration -----------------------------------------------------


def test_skill_tools_registered(client):
    r = client.get("/tools")
    names = [t["name"] for t in r.json()]
    assert "skill_load" in names
    assert "skill_list" in names


def test_skill_load_tool_finds_skill(client):
    import asyncio
    client.post("/skills", json={"name": "my-skill", "prompt": "Do the thing.", "description": "desc"})
    app = client.app
    from zayona.skilltools import skill_tools
    from zayona.tools import ToolContext
    ctx = ToolContext(workspace=app.state.settings.workspace, skills=app.state.skills)
    tool = next(t for t in skill_tools() if t.name == "skill_load")
    # Call exactly as the agent engine does: handler(args_dict, ctx) -> an awaitable.
    result = asyncio.run(tool.handler({"name": "my-skill"}, ctx))
    assert "Do the thing." in result
    assert "desc" in result


def test_skill_load_tool_missing_skill_lists_available(client):
    import asyncio
    client.post("/skills", json={"name": "known", "prompt": "x"})
    app = client.app
    from zayona.skilltools import skill_tools
    from zayona.tools import ToolContext
    ctx = ToolContext(workspace=app.state.settings.workspace, skills=app.state.skills)
    tool = next(t for t in skill_tools() if t.name == "skill_load")
    result = asyncio.run(tool.handler({"name": "unknown"}, ctx))
    assert "not found" in result
    assert "known" in result


def test_skill_list_tool(client):
    import asyncio
    client.post("/skills", json={"name": "s1", "prompt": "x", "description": "first"})
    app = client.app
    from zayona.skilltools import skill_tools
    from zayona.tools import ToolContext
    ctx = ToolContext(workspace=app.state.settings.workspace, skills=app.state.skills)
    tool = next(t for t in skill_tools() if t.name == "skill_list")
    result = asyncio.run(tool.handler({}, ctx))
    assert "s1" in result and "first" in result


def test_skill_tool_handlers_are_coroutine_functions():
    """Regression guard: every tool handler must be an async function taking (args, ctx) —
    not a plain callable — since the agent engine calls handler(args, ctx) expecting an
    awaitable. A handler that isn't async/correctly-ordered raises a plain exception that
    escapes the agent's tool-call try/except and crashes the whole SSE response."""
    import inspect
    from zayona.skilltools import skill_tools
    for t in skill_tools():
        assert inspect.iscoroutinefunction(t.handler), f"{t.name} handler must be 'async def'"
        params = list(inspect.signature(t.handler).parameters)
        assert params[:2] == ["args", "ctx"], f"{t.name} handler must take (args, ctx)"


def test_every_registered_tool_handler_is_a_proper_coroutine_function():
    """Same regression guard as above, but for the whole tool registry (built-in + memory +
    browser + skills), so this class of bug can't recur in any future tool module."""
    import inspect
    from zayona.tools import add_memory_tools, add_skill_tools, default_registry

    reg = default_registry()
    add_memory_tools(reg)
    add_skill_tools(reg)
    try:
        from zayona.browser import playwright_available
        if playwright_available():
            from zayona.tools import add_browser_tools
            add_browser_tools(reg)
    except ImportError:
        pass

    for t in reg.all():
        assert inspect.iscoroutinefunction(t.handler), f"{t.name} handler must be 'async def'"
        params = list(inspect.signature(t.handler).parameters)
        assert params[:2] == ["args", "ctx"], f"{t.name} handler must take (args, ctx), got {params[:2]}"


def test_scheduler_present_on_app_state(client):
    app = client.app
    assert app.state.scheduler is not None
    assert app.state.task_store is not None
