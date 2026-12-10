"""Thin wrapper around Ollama's /api/embeddings, used for semantic memory search.

Embedding is strictly best-effort: if the configured model isn't installed, or Ollama
is unreachable, callers get None/False back instead of an exception, and the rest of
Zayona (in particular the memory store) falls back to plain keyword (FTS5) search.
"""

from __future__ import annotations

import logging
import math

import httpx

log = logging.getLogger(__name__)

DEFAULT_EMBEDDING_MODEL = "nomic-embed-text"


class EmbeddingError(Exception):
    """Raised by embed_text(); callers are expected to catch it and degrade gracefully."""


def embed_text(ollama_url: str, model: str, text: str, timeout: float = 10.0) -> list[float]:
    """Return the embedding vector for `text`, or raise EmbeddingError."""
    text = text.strip()
    if not text:
        raise EmbeddingError("Cannot embed empty text.")
    try:
        resp = httpx.post(f"{ollama_url}/api/embeddings", json={"model": model, "prompt": text}, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
    except (httpx.HTTPError, ValueError) as e:
        raise EmbeddingError(f"Could not reach Ollama for embeddings: {e}") from e
    vec = data.get("embedding")
    if not isinstance(vec, list) or not vec or not all(isinstance(x, (int, float)) for x in vec):
        raise EmbeddingError(f"Ollama returned no usable embedding (is '{model}' installed?)")
    return [float(x) for x in vec]


def try_embed_text(ollama_url: str, model: str, text: str, timeout: float = 10.0) -> list[float] | None:
    """Like embed_text(), but swallows failures and returns None instead of raising."""
    try:
        return embed_text(ollama_url, model, text, timeout)
    except EmbeddingError as e:
        log.info("Skipping embedding (will fall back to keyword search): %s", e)
        return None


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)
