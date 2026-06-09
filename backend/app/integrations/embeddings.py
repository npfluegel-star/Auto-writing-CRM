"""Embeddings provider for semantic search.

Uses Voyage AI (Anthropic's recommended embeddings provider) when ``VOYAGE_API_KEY`` is
set. With no key it falls back to a **deterministic local pseudo-embedding** so the
vector-store + cosine-search infrastructure runs end-to-end in dev/CI without external
calls or spend. The fallback is intentionally non-semantic (it only makes identical text
map to identical vectors); set a real key for meaningful semantic results.
"""

from __future__ import annotations

import hashlib
import logging
import math

from app.core.config import EMBEDDING_DIM, settings

logger = logging.getLogger("crm.embeddings")


def _normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / norm for x in vec]


def _fallback_embed(text: str) -> list[float]:
    """Deterministic unit vector derived from the text hash (non-semantic, dev only)."""
    out: list[float] = []
    counter = 0
    while len(out) < EMBEDDING_DIM:
        digest = hashlib.sha256(f"{counter}:{text}".encode()).digest()
        # Map each byte into [-1, 1).
        out.extend((b - 128) / 128.0 for b in digest)
        counter += 1
    return _normalize(out[:EMBEDDING_DIM])


async def embed_texts(texts: list[str]) -> list[list[float]]:
    """Embed a batch of texts into EMBEDDING_DIM-dimensional unit vectors."""
    if not texts:
        return []
    if not settings.voyage_api_key:
        logger.info("VOYAGE_API_KEY unset — using deterministic fallback embeddings")
        return [_fallback_embed(t) for t in texts]

    import httpx

    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.post(
            "https://api.voyageai.com/v1/embeddings",
            headers={"Authorization": f"Bearer {settings.voyage_api_key}"},
            json={"input": texts, "model": settings.embedding_model},
        )
        r.raise_for_status()
        data = r.json()
    # Preserve input order.
    return [item["embedding"] for item in sorted(data["data"], key=lambda d: d["index"])]


async def embed_query(text: str) -> list[float]:
    return (await embed_texts([text]))[0]
