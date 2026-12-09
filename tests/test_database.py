import sqlite3
import time

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from zayona.app import create_app
from zayona.config import Settings
from zayona.db import (
    DatabaseCorruptError,
    backup_database,
    has_pending_migrations,
    init_database,
    make_engine,
    run_migrations,
)
from zayona.memory import MemoryEntry  # registers memory table with Base.metadata
from zayona.skills import Skill  # registers skills table with Base.metadata
from zayona.scheduler import Notification, ScheduledTask  # registers scheduler tables
from zayona.mcpservers import McpServer  # registers mcp_servers table with Base.metadata
from zayona.models import Base, Message
from zayona.repository import ConversationRepo, NotFoundError, SettingsRepo


def make_settings(tmp_path) -> Settings:
    return Settings(
        data_dir=tmp_path, _env_file=None, ollama_url="http://127.0.0.1:1", ollama_timeout_s=0.2
    )


@pytest.fixture
def engine(tmp_path):
    eng = make_engine(tmp_path / "t.db")
    run_migrations(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(make_settings(tmp_path))) as c:
        yield c


# ---- migrations / schema -------------------------------------------------


def test_migrations_create_schema_and_reach_head(engine):
    assert not has_pending_migrations(engine)
    with engine.connect() as conn:
        tables = set(
            conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type='table'").scalars()
        )
    assert {"conversations", "messages", "settings", "alembic_version"} <= tables


def test_models_match_migrations(engine):
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    # Exclude FTS5 virtual tables (memory_fts and its shadow tables) — SQLAlchemy
    # has no ORM representation for virtual tables, so alembic reports them as
    # "extra tables to remove" even though they were created by the migration.
    real_diff = [
        d for d in diff
        if not (d[0] == "remove_table" and "_fts" in d[1].name)
    ]
    assert real_diff == []


def test_migrations_are_idempotent(engine):
    run_migrations(engine)
    assert not has_pending_migrations(engine)


def test_foreign_keys_enforced(engine):
    with Session(engine) as s:
        s.add(Message(conversation_id="missing", role="user", content="x"))
        with pytest.raises(IntegrityError):
            s.commit()


def test_role_check_constraint(engine):
    with Session(engine) as s:
        conv = ConversationRepo(s).create("c")
        s.add(Message(conversation_id=conv.id, role="bogus", content="x"))
        with pytest.raises(IntegrityError):
            s.commit()


# ---- repository ----------------------------------------------------------


def test_conversation_crud_and_cascade(engine):
    with Session(engine, expire_on_commit=False) as s:
        repo = ConversationRepo(s)
        conv = repo.create("First")
        repo.add_message(conv.id, "user", "hi")
        repo.add_message(conv.id, "assistant", "hello")
        assert [m.content for m in repo.messages(conv.id)] == ["hi", "hello"]
        repo.rename(conv.id, "  Renamed  ")
        assert repo.get(conv.id).title == "Renamed"
        repo.delete(conv.id)
        with pytest.raises(NotFoundError):
            repo.get(conv.id)
        assert s.query(Message).count() == 0  # messages removed with the conversation


def test_default_title_and_validation(engine):
    with Session(engine, expire_on_commit=False) as s:
        repo = ConversationRepo(s)
        assert repo.create().title == "New conversation"
        conv = repo.create("x")
        with pytest.raises(ValueError):
            repo.rename(conv.id, "   ")
        with pytest.raises(ValueError):
            repo.add_message(conv.id, "bogus", "x")
        with pytest.raises(ValueError):
            repo.add_message(conv.id, "user", "")
        with pytest.raises(NotFoundError):
            repo.add_message("nope", "user", "x")


def test_list_orders_by_recent_activity_with_counts(engine):
    with Session(engine, expire_on_commit=False) as s:
        repo = ConversationRepo(s)
        a = repo.create("A")
        time.sleep(0.05)
        b = repo.create("B")
        assert [c.title for c, _ in repo.list_with_counts()] == ["B", "A"]
        time.sleep(0.05)
        repo.add_message(a.id, "user", "bump")
        rows = repo.list_with_counts()
        assert [(c.title, n) for c, n in rows] == [("A", 1), ("B", 0)]
        assert len(repo.list_with_counts(limit=1)) == 1
        assert b.id == repo.list_with_counts(limit=1, offset=1)[0][0].id


def test_timestamps_are_timezone_aware(engine):
    with Session(engine) as s:
        conv = ConversationRepo(s).create("tz")
        s.expire_all()
        assert conv.created_at.tzinfo is not None


def test_settings_repo(engine):
    with Session(engine) as s:
        repo = SettingsRepo(s)
        assert repo.get("model", "none") == "none"
        repo.set("model", "a")
        repo.set("model", "b")
        repo.set("theme", "dark")
        assert repo.get("model") == "b"
        assert repo.all() == {"model": "b", "theme": "dark"}


# ---- API -----------------------------------------------------------------


def test_api_full_flow(client):
    r = client.post("/conversations", json={"title": "Chat 1", "model": "qwen3.5:4b"})
    assert r.status_code == 201
    cid = r.json()["id"]
    assert client.post(f"/conversations/{cid}/messages", json={"role": "user", "content": "hi"}).status_code == 201
    client.post(f"/conversations/{cid}/messages", json={"role": "assistant", "content": "hello"})

    detail = client.get(f"/conversations/{cid}").json()
    assert detail["message_count"] == 2
    assert [m["role"] for m in detail["messages"]] == ["user", "assistant"]
    assert [m["content"] for m in client.get(f"/conversations/{cid}/messages").json()] == ["hi", "hello"]

    renamed = client.patch(f"/conversations/{cid}", json={"title": "Renamed"}).json()
    assert renamed["title"] == "Renamed" and renamed["message_count"] == 2
    assert [c["id"] for c in client.get("/conversations").json()] == [cid]

    assert client.delete(f"/conversations/{cid}").status_code == 204
    assert client.get(f"/conversations/{cid}").status_code == 404
    assert client.get("/conversations").json() == []


def test_api_not_found(client):
    assert client.get("/conversations/nope").status_code == 404
    assert client.patch("/conversations/nope", json={"title": "x"}).status_code == 404
    assert client.delete("/conversations/nope").status_code == 404
    assert client.post("/conversations/nope/messages", json={"role": "user", "content": "x"}).status_code == 404
    assert client.get("/conversations/nope/messages").status_code == 404


@pytest.mark.parametrize(
    "method,url,body",
    [
        ("post", "/conversations", {"title": "   "}),
        ("post", "/conversations", {"title": "x" * 201}),
        ("patch", "/conversations/any", {"title": ""}),
        ("post", "/conversations/any/messages", {"role": "bogus", "content": "x"}),
        ("post", "/conversations/any/messages", {"role": "user", "content": ""}),
        ("get", "/conversations?limit=0", None),
        ("get", "/conversations?offset=-1", None),
    ],
)
def test_api_rejects_invalid_input(client, method, url, body):
    r = getattr(client, method)(url, **({"json": body} if body is not None else {}))
    assert r.status_code == 422


def test_unicode_and_large_content_roundtrip(client):
    cid = client.post("/conversations", json={"title": "नमस्ते 你好 🚀"}).json()["id"]
    content = "héllo 🚀\n" * 5000
    client.post(f"/conversations/{cid}/messages", json={"role": "user", "content": content})
    detail = client.get(f"/conversations/{cid}").json()
    assert detail["title"] == "नमस्ते 你好 🚀"
    assert detail["messages"][0]["content"] == content


def test_data_survives_restart(tmp_path):
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings)) as c:
        cid = c.post("/conversations", json={"title": "Persist me"}).json()["id"]
        c.post(f"/conversations/{cid}/messages", json={"role": "user", "content": "hello"})
    with TestClient(create_app(settings)) as c2:
        body = c2.get(f"/conversations/{cid}").json()
    assert body["title"] == "Persist me"
    assert body["messages"][0]["content"] == "hello"


def test_health_reports_database(client):
    assert client.get("/health").json()["database"]["ok"] is True


def test_database_error_returns_503_not_500(client, monkeypatch):
    def boom(self, *a, **k):
        raise OperationalError("SELECT", {}, Exception("database is locked"))

    monkeypatch.setattr(ConversationRepo, "list_with_counts", boom)
    r = client.get("/conversations")
    assert r.status_code == 503
    assert "Database error" in r.json()["detail"]
    assert "locked" not in r.json()["detail"]  # internals are logged, not leaked


def test_failed_write_rolls_back(engine, monkeypatch):
    with Session(engine, expire_on_commit=False) as s:
        repo = ConversationRepo(s)
        real_commit = s.commit
        calls = {"n": 0}

        def flaky_commit():
            calls["n"] += 1
            if calls["n"] == 1:
                raise OperationalError("COMMIT", {}, Exception("disk I/O error"))
            real_commit()

        monkeypatch.setattr(s, "commit", flaky_commit)
        with pytest.raises(OperationalError):
            repo.create("lost")
        assert repo.list_with_counts() == []  # nothing half-written
        repo.create("ok")
        assert [c.title for c, _ in repo.list_with_counts()] == ["ok"]


# ---- recovery / backup ---------------------------------------------------


def test_corrupt_database_is_refused_and_untouched(tmp_path):
    db = tmp_path / "zayona.db"
    db.write_bytes(b"this is definitely not a sqlite database" * 100)
    before = db.read_bytes()
    with pytest.raises(DatabaseCorruptError, match="not a valid SQLite"):
        init_database(make_settings(tmp_path))
    assert db.read_bytes() == before


def test_app_refuses_to_start_on_corrupt_database(tmp_path):
    (tmp_path / "zayona.db").write_bytes(b"garbage" * 200)
    with pytest.raises(DatabaseCorruptError):
        with TestClient(create_app(make_settings(tmp_path))):
            pass


def test_backup_not_made_for_fresh_or_up_to_date_database(tmp_path):
    settings = make_settings(tmp_path)
    init_database(settings).dispose()  # fresh
    init_database(settings).dispose()  # already at head
    assert not settings.backup_dir.exists() or not list(settings.backup_dir.glob("*.db"))


def test_existing_unversioned_database_is_backed_up_before_migrating(tmp_path):
    db = tmp_path / "zayona.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE legacy (x)")
    con.execute("INSERT INTO legacy VALUES (1)")
    con.commit()
    con.close()
    settings = make_settings(tmp_path)
    init_database(settings).dispose()
    backups = list(settings.backup_dir.glob("*.db"))
    assert len(backups) == 1
    b = sqlite3.connect(backups[0])
    try:
        assert b.execute("SELECT x FROM legacy").fetchone() == (1,)
    finally:
        b.close()


def test_backup_database_is_a_valid_copy(engine, tmp_path):
    with Session(engine, expire_on_commit=False) as s:
        ConversationRepo(s).create("keep me")
    dest = backup_database(tmp_path / "t.db", tmp_path / "bk", label="manual")
    con = sqlite3.connect(dest)
    try:
        assert con.execute("SELECT title FROM conversations").fetchone() == ("keep me",)
    finally:
        con.close()
