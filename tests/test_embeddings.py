"""Tests for Phase 14's embedding-based semantic memory search."""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine

from zayona.embeddings import EmbeddingError, cosine_similarity, embed_text, try_embed_text
from zayona.memory import MemoryStore


# ---- embeddings.py: pure helpers -------------------------------------------------------------


def test_cosine_similarity_identical_vectors_is_one():
    v = [1.0, 2.0, 3.0]
    assert cosine_similarity(v, v) == pytest.approx(1.0)


def test_cosine_similarity_orthogonal_vectors_is_zero():
    assert cosine_similarity([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)


def test_cosine_similarity_handles_zero_vector_or_mismatched_length():
    assert cosine_similarity([], [1.0]) == 0.0
    assert cosine_similarity([0.0, 0.0], [1.0, 2.0]) == 0.0
    assert cosine_similarity([1.0, 2.0], [1.0, 2.0, 3.0]) == 0.0


def test_embed_text_raises_embedding_error_when_unreachable():
    with pytest.raises(EmbeddingError):
        embed_text("http://127.0.0.1:1", "nomic-embed-text", "hello", timeout=0.2)


def test_embed_text_rejects_empty_text():
    with pytest.raises(EmbeddingError):
        embed_text("http://127.0.0.1:11434", "nomic-embed-text", "   ")


def test_try_embed_text_swallows_failure_and_returns_none():
    assert try_embed_text("http://127.0.0.1:1", "nomic-embed-text", "hello", timeout=0.2) is None


def test_embed_text_rejects_bad_response_shape(monkeypatch):
    class FakeResp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"embedding": "not-a-list"}

    monkeypatch.setattr("httpx.post", lambda *a, **k: FakeResp())
    with pytest.raises(EmbeddingError, match="no usable embedding"):
        embed_text("http://127.0.0.1:11434", "nomic-embed-text", "hello")


# ---- MemoryStore: embedder wiring ------------------------------------------------------------


@pytest.fixture
def engine(tmp_path):
    from zayona.config import Settings
    from zayona.db import init_database

    s = Settings(data_dir=str(tmp_path), secret_key="test" * 8)
    return init_database(s)


def fake_embedder(vectors: dict[str, list[float]]):
    """A deterministic stand-in for a real embedding model, keyed by substring match."""

    def embedder(text: str) -> list[float] | None:
        for needle, vec in vectors.items():
            if needle in text.lower():
                return vec
        return None

    return embedder


def test_set_without_embedder_stores_no_embedding(engine):
    mem = MemoryStore(engine)
    entry = mem.set("fact", "the sky is blue")
    assert entry["has_embedding"] is False


def test_set_with_embedder_stores_an_embedding(engine):
    mem = MemoryStore(engine, embedder=fake_embedder({"blue": [1.0, 0.0]}), embedding_model="fake-model")
    entry = mem.set("fact", "the sky is blue")
    assert entry["has_embedding"] is True


def test_set_with_embedder_that_returns_none_degrades_gracefully(engine):
    mem = MemoryStore(engine, embedder=lambda text: None, embedding_model="fake-model")
    entry = mem.set("fact", "anything")
    assert entry["has_embedding"] is False


def test_semantic_search_finds_conceptually_related_entry_with_no_shared_keywords(engine):
    # "ocean" and "sea" share no keywords, but we fake their embeddings to be identical,
    # simulating a real embedding model recognizing them as semantically related.
    vectors = {"ocean": [1.0, 0.0, 0.0], "sea": [1.0, 0.0, 0.0], "mountain": [0.0, 1.0, 0.0]}
    mem = MemoryStore(engine, embedder=fake_embedder(vectors), embedding_model="fake-model")
    mem.set("fav-place", "I love the open ocean")
    mem.set("other-place", "I love climbing a mountain")

    results = mem.search("sea", limit=5)
    keys = [r["key"] for r in results]
    assert "fav-place" in keys  # found via semantic similarity, not keyword overlap
    assert "other-place" not in keys


def test_keyword_hits_are_listed_before_semantic_only_hits(engine):
    vectors = {"javascript": [1.0, 0.0], "python": [1.0, 0.0]}  # faked as "similar"
    mem = MemoryStore(engine, embedder=fake_embedder(vectors), embedding_model="fake-model")
    mem.set("exact", "I write javascript every day")
    mem.set("semantic-only", "I write python every day")

    results = mem.search("javascript", limit=5)
    keys = [r["key"] for r in results]
    assert keys[0] == "exact"  # keyword match ranked first
    assert "semantic-only" in keys  # semantic-only match still included


def test_search_respects_limit_across_keyword_and_semantic_hits(engine):
    vectors = {f"topic{i}": [1.0, float(i)] for i in range(10)}
    mem = MemoryStore(engine, embedder=fake_embedder(vectors), embedding_model="fake-model")
    for i in range(10):
        mem.set(f"k{i}", f"note about topic{i}")

    results = mem.search("topic0", limit=3)
    assert len(results) <= 3


def test_search_without_embedder_behaves_exactly_as_keyword_only(engine):
    mem = MemoryStore(engine)
    mem.set("a", "hello world")
    mem.set("b", "goodbye world")
    results = mem.search("hello")
    assert [r["key"] for r in results] == ["a"]
