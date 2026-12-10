"""Persistent memory store: key/value facts with FTS5 keyword search plus optional
embedding-based semantic search (see embeddings.py)."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Callable, Optional

from sqlalchemy import String, Text, delete, select, text, update
from sqlalchemy.orm import Mapped, Session, mapped_column

from .embeddings import cosine_similarity
from .models import Base

log = logging.getLogger(__name__)

Embedder = Callable[[str], "list[float] | None"]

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
    embedding: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # JSON list[float], or NULL
    embedding_model: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "value": self.value,
            "tags": json.loads(self.tags or "[]"),
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "has_embedding": self.embedding is not None,
        }

    def _embedding_vector(self) -> list[float] | None:
        if self.embedding is None:
            return None
        try:
            return json.loads(self.embedding)
        except (ValueError, TypeError):
            return None


class MemoryStore:
    """Thread-safe memory store; each method opens its own short-lived Session.

    `embedder`, if given, is called with the entry's text on every set() to compute a
    semantic-search vector (see embeddings.py). It must never raise -- on failure
    (model not installed, Ollama unreachable) it should return None, in which case the
    entry is stored exactly as before, with no embedding, and search() quietly falls
    back to keyword (FTS5) matching alone for it.
    """

    def __init__(self, engine, embedder: Embedder | None = None, embedding_model: str | None = None) -> None:
        self._engine = engine
        self._embedder = embedder
        self._embedding_model = embedding_model

    # ---- write -------------------------------------------------------------------------------

    def set(self, key: str, value: str, tags: list[str] | None = None) -> dict:
        """Store or replace a memory entry. Returns the saved entry."""
        key = _validate_key(key)
        value = _validate_value(value)
        tags_j = _validate_tags(tags or [])
        now = _now()
        vector = self._embedder(f"{key}: {value}") if self._embedder is not None else None
        embedding_j = json.dumps(vector) if vector is not None else None
        embedding_model = self._embedding_model if vector is not None else None
        with Session(self._engine) as s, s.begin():
            existing = s.scalar(select(MemoryEntry).where(MemoryEntry.key == key))
            if existing:
                existing.value = value
                existing.tags = tags_j
                existing.updated_at = now
                existing.embedding = embedding_j
                existing.embedding_model = embedding_model
                entry = existing
            else:
                entry = MemoryEntry(
                    key=key, value=value, tags=tags_j, created_at=now, updated_at=now,
                    embedding=embedding_j, embedding_model=embedding_model,
                )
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

    def _keyword_search(self, s: Session, query: str, limit: int) -> list[dict]:
        """Full-text search using FTS5. Falls back to LIKE if FTS unavailable."""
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
                    "has_embedding": None,  # not fetched by this query; search() fills it in if needed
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

    def _semantic_search(self, s: Session, query: str, limit: int) -> list[dict]:
        """Rank entries that have a stored embedding by cosine similarity to the query."""
        if self._embedder is None:
            return []
        query_vector = self._embedder(query)
        if query_vector is None:
            return []
        candidates = s.scalars(select(MemoryEntry).where(MemoryEntry.embedding.is_not(None)))
        scored = []
        for e in candidates:
            vec = e._embedding_vector()
            if vec is None:
                continue
            score = cosine_similarity(query_vector, vec)
            if score > 0:
                scored.append((score, e))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [e.to_dict() for _, e in scored[:limit]]

    def search(self, query: str, limit: int = 10) -> list[dict]:
        """Keyword (FTS5) search, blended with embedding-based semantic search when available.

        Keyword hits are listed first (they're an exact textual match, the more
        confident signal); semantic-only hits -- conceptually related entries that
        don't share the query's exact words -- fill any remaining slots up to `limit`.
        """
        query = query.strip()
        if not query:
            return self.list(limit=limit)
        with Session(self._engine) as s:
            keyword_hits = self._keyword_search(s, query, limit)
            seen_keys = {r["key"] for r in keyword_hits}
            remaining = limit - len(keyword_hits)
            semantic_hits = self._semantic_search(s, query, limit) if remaining > 0 else []
            merged = list(keyword_hits)
            for hit in semantic_hits:
                if hit["key"] not in seen_keys and len(merged) < limit:
                    merged.append(hit)
                    seen_keys.add(hit["key"])
            return merged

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
