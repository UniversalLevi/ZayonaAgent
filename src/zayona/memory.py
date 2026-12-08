"""Persistent memory store: key/value facts with FTS5 full-text search."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import String, Text, delete, select, text, update
from sqlalchemy.orm import Mapped, Session, mapped_column

from .models import Base

log = logging.getLogger(__name__)

_MAX_KEY = 200
_MAX_VALUE = 8000
_MAX_TAGS = 20
_TAG_MAX = 50


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class MemoryEntry(Base):
    __tablename__ = "memory_entries"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    tags: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    created_at: Mapped[datetime] = mapped_column(nullable=False)
    updated_at: Mapped[datetime] = mapped_column(nullable=False)

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "value": self.value,
            "tags": json.loads(self.tags or "[]"),
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }


class MemoryStore:
    """Thread-safe memory store; each method opens its own short-lived Session."""

    def __init__(self, engine) -> None:
        self._engine = engine

    # ---- write -------------------------------------------------------------------------------

    def set(self, key: str, value: str, tags: list[str] | None = None) -> dict:
        """Store or replace a memory entry. Returns the saved entry."""
        key = _validate_key(key)
        value = _validate_value(value)
        tags_j = _validate_tags(tags or [])
        now = _now()
        with Session(self._engine) as s, s.begin():
            existing = s.scalar(select(MemoryEntry).where(MemoryEntry.key == key))
            if existing:
                existing.value = value
                existing.tags = tags_j
                existing.updated_at = now
                entry = existing
            else:
                entry = MemoryEntry(key=key, value=value, tags=tags_j, created_at=now, updated_at=now)
                s.add(entry)
            s.flush()
            return entry.to_dict()

    def delete(self, key: str) -> bool:
        """Delete a memory entry. Returns True if it existed."""
        with Session(self._engine) as s, s.begin():
            n = s.execute(delete(MemoryEntry).where(MemoryEntry.key == key)).rowcount
        return n > 0

    # ---- read --------------------------------------------------------------------------------

    def get(self, key: str) -> dict | None:
        with Session(self._engine) as s:
            entry = s.scalar(select(MemoryEntry).where(MemoryEntry.key == key))
            return entry.to_dict() if entry else None

    def list(self, tag: str | None = None, limit: int = 50) -> list[dict]:
        """List entries, optionally filtered by tag."""
        with Session(self._engine) as s:
            q = select(MemoryEntry).order_by(MemoryEntry.updated_at.desc()).limit(limit)
            entries = list(s.scalars(q))
        if tag:
            entries = [e for e in entries if tag in json.loads(e.tags or "[]")]
        return [e.to_dict() for e in entries]

    def search(self, query: str, limit: int = 10) -> list[dict]:
        """Full-text search using FTS5. Falls back to LIKE if FTS unavailable."""
        query = query.strip()
        if not query:
            return self.list(limit=limit)
        with Session(self._engine) as s:
            try:
                rows = s.execute(
                    text(
                        "SELECT e.key, e.value, e.tags, e.created_at, e.updated_at "
                        "FROM memory_fts f JOIN memory_entries e ON e.id = f.rowid "
                        "WHERE memory_fts MATCH :q ORDER BY rank LIMIT :lim"
                    ),
                    {"q": query, "lim": limit},
                ).fetchall()
                return [
                    {
                        "key": r[0],
                        "value": r[1],
                        "tags": json.loads(r[2] or "[]"),
                        "created_at": r[3] if isinstance(r[3], str) else r[3].isoformat(),
                        "updated_at": r[4] if isinstance(r[4], str) else r[4].isoformat(),
                    }
                    for r in rows
                ]
            except Exception:
                # FTS not available — simple LIKE fallback
                like = f"%{query}%"
                entries = s.scalars(
                    select(MemoryEntry)
                    .where((MemoryEntry.key.ilike(like)) | (MemoryEntry.value.ilike(like)))
                    .order_by(MemoryEntry.updated_at.desc())
                    .limit(limit)
                )
                return [e.to_dict() for e in entries]

    def context_snippet(self, limit: int = 20) -> str:
        """Return a compact text block of recent memories for injection into the system prompt."""
        entries = self.list(limit=limit)
        if not entries:
            return ""
        lines = ["Persistent memories (facts you have stored about the user and their preferences):"]
        for e in entries:
            tags_part = f" [{', '.join(e['tags'])}]" if e["tags"] else ""
            lines.append(f"- {e['key']}{tags_part}: {e['value'][:200]}")
        return "\n".join(lines)


# ---- validation --------------------------------------------------------------------------


def _validate_key(key: str) -> str:
    key = key.strip()
    if not key:
        raise ValueError("Memory key must not be empty.")
    if len(key) > _MAX_KEY:
        raise ValueError(f"Memory key must be at most {_MAX_KEY} characters.")
    return key


def _validate_value(value: str) -> str:
    if len(value) > _MAX_VALUE:
        raise ValueError(f"Memory value must be at most {_MAX_VALUE} characters.")
    return value


def _validate_tags(tags: list) -> str:
    if len(tags) > _MAX_TAGS:
        raise ValueError(f"At most {_MAX_TAGS} tags per entry.")
    cleaned = [str(t)[:_TAG_MAX].strip() for t in tags if str(t).strip()]
    return json.dumps(cleaned)
