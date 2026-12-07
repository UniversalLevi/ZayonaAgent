import asyncio
import os
import shutil
import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient

from test_agent import ToolProvider, call, kinds, run_agent
from test_chat import settings_for
from zayona.app import create_app
from zayona.devtools import check_policy, parse_command, run_process
from zayona.projects import ProjectError, ProjectManager
from zayona.tools import ToolContext, ToolError, default_registry, is_sensitive, validate_args

HAS_GIT = shutil.which("git") is not None


@pytest.fixture
def proj(tmp_path):
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("def add(a, b):\n    return a + b\n\nprint(add(1, 2))\n")
    (root / "README.md").write_text("# Demo\nhello world\n")
    (root / "node_modules").mkdir()
    (root / "node_modules" / "junk.js").write_text("hello world")
    return root


async def run(name, root, **args):
    tool = default_registry().get(name)
    ctx = ToolContext(root, 4000, 10)
    return await tool.handler(validate_args(tool.parameters, args), ctx)


def git(root, *a):
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True)


# ---- search / inspection ------------------------------------------------------------------------


async def test_search_finds_text_and_skips_junk_and_secrets(proj):
    (proj / ".env").write_text("hello SECRET")
    out = await run("search_files", proj, pattern="hello")
    assert "README.md:2: hello world" in out and "node_modules" not in out and ".env" not in out
    assert "src/app.py:1: def add" in await run("search_files", proj, pattern="def\\s+add", regex=True)
    assert "src/app.py" in await run("search_files", proj, pattern="add", glob="src/*.py")
    assert "No matches" in await run("search_files", proj, pattern="zzzz")
    with pytest.raises(ToolError, match="Invalid regular"):
        await run("search_files", proj, pattern="(", regex=True)


async def test_find_files_and_overview(proj):
    assert (await run("find_files", proj, pattern="*.py")).splitlines() == ["src/app.py"]
    out = await run("project_overview", proj)
    assert "Project: proj" in out and "README.md" in out and "src/" in out and "node_modules" not in out


async def test_read_file_line_ranges_and_secret_protection(proj):
    assert await run("read_file", proj, path="src/app.py", start=1, end=2) == "1: def add(a, b):\n2:     return a + b"
    for name in (".env", ".env.local", "id_rsa", "server.pem", ".npmrc"):
        (proj / name).write_text("secret")
        with pytest.raises(ToolError, match="credentials"):
            await run("read_file", proj, path=name)
    (proj / ".env.example").write_text("KEY=")
    assert await run("read_file", proj, path=".env.example") == "KEY="
    assert is_sensitive(proj / "x" / ".ENV")


async def test_git_dir_is_off_limits(proj):
    (proj / ".git").mkdir()
    (proj / ".git" / "config").write_text("x")
    for name, extra in (("read_file", {}), ("edit_file", {"old_str": "x", "new_str": "y"}), ("write_file", {"content": "z"})):
        with pytest.raises(ToolError, match="off limits"):
            await run(name, proj, path=".git/config", **extra)


# ---- edit / delete / restore ---------------------------------------------------------------------


async def test_edit_replaces_exactly_once_and_keeps_a_backup(proj):
    msg = await run("edit_file", proj, path="src/app.py", old_str="a + b", new_str="a * b")
    assert "return a * b" in (proj / "src" / "app.py").read_text() and "version" in msg
    with pytest.raises(ToolError, match="not found"):
        await run("edit_file", proj, path="src/app.py", old_str="nonexistent", new_str="x")
    with pytest.raises(ToolError, match="matches 2 places"):
        await run("edit_file", proj, path="src/app.py", old_str="add", new_str="plus")
    with pytest.raises(ToolError, match="must not be empty"):
        await run("edit_file", proj, path="src/app.py", old_str="", new_str="x")
    with pytest.raises(ToolError, match="does not exist"):
        await run("edit_file", proj, path="nope.py", old_str="a", new_str="b")


async def test_edit_preserves_windows_line_endings(proj):
    f = proj / "win.txt"
    f.write_bytes(b"one\r\ntwo\r\nthree\r\n")
    await run("edit_file", proj, path="win.txt", old_str="one\ntwo", new_str="uno\ndos")  # model writes \n
    assert f.read_bytes() == b"uno\r\ndos\r\nthree\r\n"


async def test_delete_and_restore_round_trip(proj):
    original = (proj / "README.md").read_text()
    await run("delete_file", proj, path="README.md")
    assert not (proj / "README.md").exists()
    assert "README.md" in await run("list_backups", proj)
    await run("restore_file", proj, path="README.md")
    assert (proj / "README.md").read_text() == original
    with pytest.raises(ToolError, match="not an existing file"):
        await run("delete_file", proj, path="src")
    with pytest.raises(ToolError, match="No saved versions"):
        await run("restore_file", proj, path="src/app.py")


async def test_restore_goes_back_to_a_chosen_version(proj):
    f = proj / "src" / "app.py"
    v0 = f.read_text()
    await run("edit_file", proj, path="src/app.py", old_str="a + b", new_str="a - b")
    await run("edit_file", proj, path="src/app.py", old_str="a - b", new_str="a * b")
    versions = [line.split()[0] for line in (await run("list_backups", proj, path="src/app.py")).splitlines()]
    assert len(versions) == 2
    await run("restore_file", proj, path="src/app.py", version=versions[-1])  # oldest
    assert f.read_text() == v0
    with pytest.raises(ToolError, match="No version"):
        await run("restore_file", proj, path="src/app.py", version="19990101-000000")


def test_diff_lines_are_separated_even_without_a_trailing_newline(tmp_path):
    from zayona.tools import make_diff
    assert make_diff("f", "Hello World!", "Hello Universe!").splitlines()[-2:] == ["-Hello World!", "+Hello Universe!"]


@pytest.mark.skipif(not HAS_GIT, reason="git not installed")
async def test_git_does_not_climb_into_a_parent_repository(tmp_path):
    git(tmp_path, "init", "-q")
    inner = tmp_path / "workspace"
    inner.mkdir()
    with pytest.raises(ToolError, match="not a git repository"):
        await run("git_status", inner)


async def test_run_tests_says_so_when_no_tests_exist(proj):
    (proj / "tests").mkdir()
    assert (await run("run_tests", proj)).startswith("Tests NO TESTS WERE COLLECTED")


def test_previews_show_a_diff_before_anything_changes(proj):
    ctx = ToolContext(proj)
    edit = default_registry().get("edit_file")
    diff = edit.preview({"path": "src/app.py", "old_str": "a + b", "new_str": "a * b"}, ctx)
    assert "-    return a + b" in diff and "+    return a * b" in diff
    assert "a + b" in (proj / "src" / "app.py").read_text()  # untouched
    assert "will fail" in edit.preview({"path": "src/app.py", "old_str": "zzz", "new_str": "q"}, ctx)
    write = default_registry().get("write_file")
    assert "+brand new" in write.preview({"path": "new.txt", "content": "brand new\n"}, ctx)


# ---- git -----------------------------------------------------------------------------------------


@pytest.mark.skipif(not HAS_GIT, reason="git not installed")
async def test_git_tools_report_status_diff_and_log(proj):
    with pytest.raises(ToolError, match="not a git repository"):
        await run("git_status", proj)
    git(proj, "init", "-q")
    git(proj, "add", "src", "README.md")
    git(proj, "commit", "-qm", "first commit")
    assert "first commit" in await run("git_log", proj)
    assert (await run("git_diff", proj)).startswith("(no changes")
    await run("edit_file", proj, path="src/app.py", old_str="a + b", new_str="a * b")
    assert "src/app.py" in await run("git_status", proj)
    diff = await run("git_diff", proj)
    assert "-    return a + b" in diff and "+    return a * b" in diff
    assert "app.py" in await run("git_diff", proj, path="src/app.py")
    assert ".zayona-backups" not in await run("git_status", proj)  # backups are git-ignored automatically


# ---- running commands -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "cmd",
    ["rm -rf x", "del /s x", "powershell -c x", "cmd /c dir", "bash -c ls", "curl http://x", "/sbin/shutdown now", "C:/Windows/System32/shutdown.exe /s",
     "git push origin main", "git clone http://x", "sudo ls", "wget x"],
)
def test_dangerous_programs_are_refused(cmd):
    with pytest.raises(ToolError):
        check_policy(parse_command(cmd))


def test_normal_commands_pass_policy():
    for cmd in ("python -m pytest -q", "npm test", "git status", "git diff --stat", "node build.js", "pip list"):
        check_policy(parse_command(cmd))


async def test_run_command_captures_output_and_exit_code(proj):
    py = f'"{sys.executable}"' if os.name == "nt" else shlex_quote(sys.executable)
    out = await run("run_command", proj, command=f'{py} -c "print(\'hi\'); import sys; sys.exit(3)"')
    assert "exit code 3" in out and "hi" in out
    with pytest.raises(ToolError, match="not found"):
        await run("run_command", proj, command="definitely-not-a-program-xyz")
    with pytest.raises(ToolError, match="not allowed"):
        await run("run_command", proj, command="rm -rf /")


def shlex_quote(p):
    import shlex
    return shlex.quote(p)


async def test_run_command_runs_in_the_project_folder(proj):
    out = await run("run_command", proj, command=f'{shlex_quote(sys.executable)} -c "import os; print(os.getcwd())"')
    assert str(proj.resolve()) in out


async def test_secrets_are_not_passed_to_child_processes(proj, monkeypatch):
    monkeypatch.setenv("MY_API_TOKEN", "super-secret")
    out = await run("run_command", proj, command=f'{shlex_quote(sys.executable)} -c "import os; print(os.environ.get(\'MY_API_TOKEN\'))"')
    assert "super-secret" not in out and "None" in out


async def test_timeout_kills_the_process(proj):
    marker = proj / "alive.txt"
    code = f"import time\nopen(r'{marker}','w').write('x')\ntime.sleep(60)"
    (proj / "slow.py").write_text(code)
    t = time.monotonic()
    with pytest.raises(ToolError, match="Timed out"):
        await run("run_command", proj, command=f"{shlex_quote(sys.executable)} slow.py", timeout_s=1)
    assert time.monotonic() - t < 15 and marker.exists()


async def test_cancelling_kills_the_child_process(proj):
    pidfile = proj / "pid.txt"
    (proj / "slow.py").write_text(f"import os,time\nopen(r'{pidfile}','w').write(str(os.getpid()))\ntime.sleep(60)")
    task = asyncio.create_task(run_process([sys.executable, "slow.py"], proj, 60))
    for _ in range(100):
        if pidfile.exists() and pidfile.read_text():
            break
        await asyncio.sleep(0.1)
    pid = int(pidfile.read_text())
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.3)
    try:
        os.kill(pid, 0) if os.name != "nt" else None
        alive = os.name != "nt"
    except OSError:
        alive = False
    assert not alive


async def test_runaway_output_is_capped(proj):
    code, out, timed_out = await run_process([sys.executable, "-c", "while True: print('x'*1000)"], proj, 30)
    assert len(out) < 600_000 and not timed_out


async def test_run_tests_autodetects_pytest_and_reports_failures(proj):
    (proj / "tests").mkdir()
    (proj / "tests" / "test_app.py").write_text("def test_ok():\n    assert 1 + 1 == 2\n")
    ok = await run("run_tests", proj)
    assert ok.startswith("Tests PASSED") and "1 passed" in ok
    (proj / "tests" / "test_app.py").write_text("def test_bad():\n    assert 1 == 2\n")
    bad = await run("run_tests", proj)
    assert bad.startswith("Tests FAILED") and "assert 1 == 2" in bad  # the failure details reach the model


async def test_run_tests_without_a_test_setup_asks_for_a_command(proj):
    with pytest.raises(ToolError, match="No test setup"):
        await run("run_tests", proj)


# ---- projects ----------------------------------------------------------------------------------------


@pytest.fixture
def pm(tmp_path):
    from sqlalchemy.orm import sessionmaker
    from zayona.db import init_database
    settings = settings_for(tmp_path)
    engine = init_database(settings)
    return ProjectManager(settings, sessionmaker(engine, expire_on_commit=False)), tmp_path


def test_project_add_use_remove(pm):
    manager, tmp = pm
    a = tmp / "alpha"
    a.mkdir()
    assert manager.active()[0] == "default"
    assert manager.add(str(a)) == "alpha"
    manager.use("alpha")
    assert manager.active() == ("alpha", a.resolve())
    with pytest.raises(ProjectError, match="already exists"):
        manager.add(str(a))
    with pytest.raises(ProjectError, match="not an existing folder"):
        manager.add(str(tmp / "missing"))
    with pytest.raises(ProjectError, match="drive root|home"):
        manager.add(str(a.anchor))
    with pytest.raises(ProjectError, match="No project"):
        manager.use("ghost")
    with pytest.raises(ProjectError, match="cannot be removed"):
        manager.remove("default")
    manager.remove("alpha")
    assert manager.active()[0] == "default" and a.exists()  # the folder itself is never touched


def test_active_project_falls_back_if_its_folder_disappears(pm):
    manager, tmp = pm
    b = tmp / "beta"
    b.mkdir()
    manager.use(manager.add(str(b)))
    shutil.rmtree(b)
    assert manager.active()[0] == "default"


# ---- end to end through the agent ------------------------------------------------------------------------


def test_agent_edits_the_selected_project_after_approval_with_a_diff(tmp_path):
    proj = tmp_path / "myrepo"
    proj.mkdir()
    (proj / "a.py").write_text("x = 1\n")
    provider = ToolProvider([[call("edit_file", path="a.py", old_str="x = 1", new_str="x = 2")], "Updated."])
    with TestClient(create_app(settings_for(tmp_path, workspace_dir=tmp_path / "ws"), provider=provider)) as c:
        assert c.post("/projects", json={"path": str(proj)}).status_code == 201
        assert c.get("/projects").json()["active"] == "myrepo"
        cid = c.post("/conversations", json={}).json()["id"]
        _, ev = run_agent(c, cid, "bump x", approve=True)
        req = next(e for e in ev if e["type"] == "approval_required")
        assert "-x = 1" in req["preview"] and "+x = 2" in req["preview"]
        assert (proj / "a.py").read_text() == "x = 2\n" and ev[0]["project"] == "myrepo"
        assert provider.calls[0]["tools"] and "Active project: myrepo" in provider.calls[0]["messages"][0]["content"]
        assert provider.calls[0]["messages"][0]["content"].count("software work") == 1


def test_denied_edit_leaves_the_file_alone(tmp_path):
    proj = tmp_path / "r"
    proj.mkdir()
    (proj / "a.py").write_text("x = 1\n")
    provider = ToolProvider([[call("edit_file", path="a.py", old_str="x = 1", new_str="x = 2")], "ok"])
    with TestClient(create_app(settings_for(tmp_path), provider=provider)) as c:
        c.post("/projects", json={"path": str(proj)})
        _, ev = run_agent(c, c.post("/conversations", json={}).json()["id"], approve=False)
        assert (proj / "a.py").read_text() == "x = 1\n" and ev[-1]["status"] == "completed"


def test_run_tests_needs_approval_and_agent_sees_failures(tmp_path):
    proj = tmp_path / "r"
    (proj / "tests").mkdir(parents=True)
    (proj / "tests" / "test_x.py").write_text("def test_x():\n    assert False\n")
    provider = ToolProvider([[call("run_tests")], "Tests fail."])
    with TestClient(create_app(settings_for(tmp_path), provider=provider)) as c:
        c.post("/projects", json={"path": str(proj)})
        _, ev = run_agent(c, c.post("/conversations", json={}).json()["id"], approve=True)
        assert [e["type"] for e in ev if e["type"] in ("approval_required", "tool_result")] == ["approval_required", "tool_result"]
        result = next(e for e in ev if e["type"] == "tool_result")
        assert result["ok"] and result["output"].startswith("Tests FAILED") and "assert False" in provider.calls[1]["messages"][-1]["content"]


def test_projects_api_validation_and_origin_protection(tmp_path):
    with TestClient(create_app(settings_for(tmp_path), provider=ToolProvider([]))) as c:
        assert c.post("/projects", json={"path": str(tmp_path / "nope")}).status_code == 400
        assert c.post(f"/projects/ghost/use").status_code == 404
        assert c.delete("/projects/default").status_code == 400
        evil = {"origin": "http://evil.example"}
        assert c.post("/projects", json={"path": str(tmp_path)}, headers=evil).status_code == 403
        assert c.post("/projects/default/use", headers=evil).status_code == 403
