"""Backup and restore the whole Zayona data folder (database + workspace + .env).

A backup is a single zip file under <data_dir>/backups/. It contains:
  - zayona.db           (a consistent copy, made with SQLite's backup API)
  - workspace/           (everything the agent can read/write, recursively)
  - .env                 (if the project has one, so model/port overrides come back too)

Restoring replaces the current database and workspace with the ones in the zip.
The backend must be stopped first (the CLI command does this); this module does
not start or stop anything itself so it stays easy to test and to reuse.
"""

from __future__ import annotations

import shutil
import sqlite3
import zipfile
from datetime import datetime
from pathlib import Path

from .config import Settings

DB_ARCNAME = "zayona.db"
WORKSPACE_PREFIX = "workspace/"
ENV_ARCNAME = ".env"


def _project_env_file(settings: Settings) -> Path | None:
    # Read the env file THIS Settings instance actually resolved to (settings._env_file_used),
    # not the class default -- a Settings(_env_file=None) built for an isolated run (tests, a
    # throwaway data dir) must never pick up the real project's .env just because the class's
    # default env_file still points at it.
    env_file = settings._env_file_used
    if not env_file:
        return None
    p = Path(env_file)
    return p if p.is_file() else None


def create_backup(settings: Settings, out_path: Path | None = None) -> Path:
    """Write a new backup zip and return its path."""
    settings.backup_dir.mkdir(parents=True, exist_ok=True)
    dest = out_path or (settings.backup_dir / f"zayona-backup-{datetime.now():%Y%m%d-%H%M%S}.zip")
    dest.parent.mkdir(parents=True, exist_ok=True)

    tmp_db: Path | None = None
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if settings.db_path.exists():
            tmp_db = dest.parent / f".{dest.stem}-db.tmp"
            src = sqlite3.connect(f"{settings.db_path.as_uri()}?mode=ro", uri=True)
            dst = sqlite3.connect(tmp_db)
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
            zf.write(tmp_db, DB_ARCNAME)

        if settings.workspace.is_dir():
            for f in settings.workspace.rglob("*"):
                if f.is_file():
                    zf.write(f, WORKSPACE_PREFIX + str(f.relative_to(settings.workspace)))

        env_file = _project_env_file(settings)
        if env_file is not None:
            zf.write(env_file, ENV_ARCNAME)

    if tmp_db is not None:
        tmp_db.unlink(missing_ok=True)
    return dest


def list_backups(settings: Settings) -> list[Path]:
    if not settings.backup_dir.is_dir():
        return []
    return sorted(settings.backup_dir.glob("zayona-backup-*.zip"), reverse=True)


def inspect_backup(zip_path: Path) -> dict:
    """What a backup contains, without restoring it."""
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
    return {
        "has_database": DB_ARCNAME in names,
        "has_env": ENV_ARCNAME in names,
        "workspace_files": sum(1 for n in names if n.startswith(WORKSPACE_PREFIX) and not n.endswith("/")),
    }


def restore_backup(settings: Settings, zip_path: Path) -> dict:
    """Replace the current database and workspace with the backup's contents.

    The database and workspace are overwritten in place (not merged); the caller is
    expected to have confirmed this with the person first. Returns what was restored.
    """
    if not zip_path.is_file():
        raise FileNotFoundError(f"Backup file not found: {zip_path}")

    restored = {"database": False, "workspace_files": 0, "env": False}
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()

        if DB_ARCNAME in names:
            with zf.open(DB_ARCNAME) as src, open(settings.db_path, "wb") as dst:
                shutil.copyfileobj(src, dst)
            restored["database"] = True

        workspace_names = [n for n in names if n.startswith(WORKSPACE_PREFIX) and not n.endswith("/")]
        if workspace_names:
            if settings.workspace.is_dir():
                shutil.rmtree(settings.workspace)
            settings.workspace.mkdir(parents=True, exist_ok=True)
            for n in workspace_names:
                rel = n[len(WORKSPACE_PREFIX):]
                dest = settings.workspace / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(n) as src, open(dest, "wb") as dst:
                    shutil.copyfileobj(src, dst)
            restored["workspace_files"] = len(workspace_names)

        if ENV_ARCNAME in names:
            env_file = _project_env_file(settings)
            if env_file is not None:
                with zf.open(ENV_ARCNAME) as src, open(env_file, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                restored["env"] = True

    return restored
