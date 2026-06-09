"""Shared test fixtures.

DB-backed tests require a real Postgres (JSONB/UUID/CITEXT, trigram indexes, and
``FOR UPDATE SKIP LOCKED``). Set ``TEST_DATABASE_URL`` to enable them; otherwise they
skip. Each test gets a freshly created-and-dropped schema on its own engine.
"""

from __future__ import annotations

import os

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import _coerce_async_dsn
from app.core.db import Base

TEST_DB = os.getenv("TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(not TEST_DB, reason="TEST_DATABASE_URL not set")


@pytest.fixture
async def session_factory():
    engine = create_async_engine(_coerce_async_dsn(TEST_DB))
    async with engine.begin() as conn:
        for ext in ("citext", "pg_trgm", "fuzzystrmatch", "vector"):
            await conn.exec_driver_sql(f"CREATE EXTENSION IF NOT EXISTS {ext}")
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()
