"""Unit tests for the embeddings fallback (no DB / no network)."""

from __future__ import annotations

import math

from app.core.config import EMBEDDING_DIM
from app.integrations.embeddings import embed_texts


async def test_fallback_dim_and_unit_norm():
    [vec] = await embed_texts(["hello world"])
    assert len(vec) == EMBEDDING_DIM
    assert math.isclose(math.sqrt(sum(x * x for x in vec)), 1.0, rel_tol=1e-6)


async def test_fallback_is_deterministic_and_distinct():
    a1 = (await embed_texts(["same text"]))[0]
    a2 = (await embed_texts(["same text"]))[0]
    b = (await embed_texts(["different text"]))[0]
    assert a1 == a2  # identical text -> identical vector
    assert a1 != b
