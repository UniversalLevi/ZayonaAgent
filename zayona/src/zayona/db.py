"""SQLite engine, integrity check, pre-migration backup and migrations."""

import logging
import sqlite3
from datetime import datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, URL, create_engine, event
from sqlalchemy.exc import DatabaseError

from .config import Settings

log = logging.getLogger("zayona.db")
MIGRATIONS_DIR = Path(__file__).parent / "migrations"


class DatabaseCorruptError(RuntimeError):
    """The database file is unreadable or failed its integrity check. It is never modified."""


def make_engine(db_path: Path) -> Engine:
    engine = create_engine(
        URL.create("sqlite", database=str(db_path)),
        connect_args={"check_same_thread": False, "timeout": 5},
    )

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn, _record):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.close()

    return engine


def _alembic_config() -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    return cfg


def check_integrity(engine: Engine, db_path: Path) -> None:
    try:
        with engine.connect() as conn:
            result = conn.exec_driver_sql("PRAGMA quick_check").scalars().all()
    except DatabaseError as e:
        text = str(e).lower()
        if "not a database" in text or "malformed" in text or "encrypted" in text:
            raise DatabaseCorruptError(
                f"Database file {db_path} is not a valid SQLite database. It was left untouched. "
                f"Restore a copy from the backups folder or move the file aside."
            ) from None  # the SQLAlchemy chain adds pages of noise and no information
        raise  # e.g. "database is locked" is not corruption
    if result != ["ok"]:
        raise DatabaseCorruptError(
            f"Database {db_path} failed its integrity check: {result[:3]}. It was left untouched. "
            f"Restore a copy from the backups folder."
        )


def backup_database(db_path: Path, backup_dir: Path, label: str = "pre-migration") -> Path:
    """Consistent copy using SQLite's backup API (safe even with WAL)."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    dest = backup_dir / f"zayona-{label}-{datetime.now():%Y%m%d-%H%M%S}.db"
    src = sqlite3.connect(db_path)
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return dest


def has_pending_migrations(engine: Engine) -> bool:
    with engine.connect() as conn:
        current = MigrationContext.configure(conn).get_current_revision()
    head = ScriptDirectory.from_config(_alembic_config()).get_current_head()
    return current != head


def run_migrations(engine: Engine) -> None:
    cfg = _alembic_config()
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")


def init_database(settings: Settings) -> Engine:
    """Open the database, verify it, back it up if a migration is pending, then migrate."""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    db_path = settings.db_path
    existed = db_path.exists() and db_path.stat().st_size > 0
    engine = make_engine(db_path)
    try:
        if existed:
            check_integrity(engine, db_path)
            if has_pending_migrations(engine):
                backup = backup_database(db_path, settings.backup_dir)
                log.info("Pending migration; backed up database to %s", backup)
        run_migrations(engine)
    except DatabaseCorruptError as e:
        log.error("%s", e)
        engine.dispose()
        raise
    except Exception:
        log.exception("Database initialisation failed")
        engine.dispose()
        raise
    log.info("Database ready at %s", db_path)
    return engine
