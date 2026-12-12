import sqlite3

import pytest

from zayona.backuprestore import create_backup, inspect_backup, list_backups, restore_backup
from zayona.config import Settings


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(data_dir=tmp_path / "data", _env_file=None)


def _make_db(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    con.execute("INSERT INTO t (v) VALUES ('hello')")
    con.commit()
    con.close()


def test_create_backup_contains_database_and_workspace(settings):
    _make_db(settings.db_path)
    settings.workspace.mkdir(parents=True, exist_ok=True)
    (settings.workspace / "notes.txt").write_text("my notes")
    (settings.workspace / "sub").mkdir()
    (settings.workspace / "sub" / "a.py").write_text("print(1)")

    dest = create_backup(settings)

    assert dest.exists()
    assert dest.parent == settings.backup_dir
    info = inspect_backup(dest)
    assert info["has_database"] is True
    assert info["workspace_files"] == 2


def test_create_backup_without_database_or_workspace_still_works(settings):
    dest = create_backup(settings)
    info = inspect_backup(dest)
    assert info == {"has_database": False, "has_env": False, "workspace_files": 0}


def test_list_backups_sorted_newest_first(settings):
    assert list_backups(settings) == []
    a = create_backup(settings, settings.backup_dir / "a.zip")
    b = create_backup(settings, settings.backup_dir / "zayona-backup-20990101-000000.zip")
    found = list_backups(settings)
    assert found == [b]  # only the standard naming pattern is picked up by list_backups
    assert a.exists()


def test_restore_replaces_database_and_workspace(settings, tmp_path):
    _make_db(settings.db_path)
    settings.workspace.mkdir(parents=True, exist_ok=True)
    (settings.workspace / "keep.txt").write_text("v1")
    backup_path = create_backup(settings)

    # Mutate the "current" state after the backup was taken.
    con = sqlite3.connect(settings.db_path)
    con.execute("INSERT INTO t (v) VALUES ('goodbye')")
    con.commit()
    con.close()
    (settings.workspace / "keep.txt").write_text("v2 - changed after backup")
    (settings.workspace / "new-file-not-in-backup.txt").write_text("should be removed by restore")

    restored = restore_backup(settings, backup_path)

    assert restored["database"] is True
    assert restored["workspace_files"] == 1
    con = sqlite3.connect(settings.db_path)
    rows = con.execute("SELECT v FROM t").fetchall()
    con.close()
    assert rows == [("hello",)]
    assert (settings.workspace / "keep.txt").read_text() == "v1"
    assert not (settings.workspace / "new-file-not-in-backup.txt").exists()


def test_restore_missing_file_raises(settings, tmp_path):
    with pytest.raises(FileNotFoundError):
        restore_backup(settings, tmp_path / "does-not-exist.zip")


def test_restore_preserves_env_file_when_present(settings, tmp_path, monkeypatch):
    env_file = tmp_path / "project.env"
    env_file.write_text("ZAYONA_PORT=9000")
    # settings._env_file_used (set from the real _env_file kwarg Settings() was built with) is
    # what backuprestore reads -- not the class-level model_config default -- so a test settings
    # instance needs it set explicitly to simulate "this run really does have a project .env".
    settings._env_file_used = str(env_file)

    backup_path = create_backup(settings)
    info = inspect_backup(backup_path)
    assert info["has_env"] is True

    env_file.write_text("ZAYONA_PORT=1234")
    restored = restore_backup(settings, backup_path)
    assert restored["env"] is True
    assert env_file.read_text() == "ZAYONA_PORT=9000"
