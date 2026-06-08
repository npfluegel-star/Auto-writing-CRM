"""Job-queue smoke tests.

Require a real Postgres (the schema uses JSONB/UUID/CITEXT and ``FOR UPDATE SKIP
LOCKED``). Set ``TEST_DATABASE_URL`` to run them; otherwise they are skipped.
"""

from __future__ import annotations

import os

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import _coerce_async_dsn
from app.core.db import Base
from app.jobs import queue
from app.jobs.handlers import handle_noop

TEST_DB = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_DB, reason="TEST_DATABASE_URL not set")


@pytest.fixture
async def session_factory():
    engine = create_async_engine(_coerce_async_dsn(TEST_DB))
    async with engine.begin() as conn:
        for ext in ("citext", "pg_trgm", "fuzzystrmatch"):
            await conn.exec_driver_sql(f"CREATE EXTENSION IF NOT EXISTS {ext}")
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


async def test_enqueue_claim_complete(session_factory):
    async with session_factory() as s:
        job = await queue.enqueue(s, type="noop", payload={"x": 1})
        await s.commit()
        job_id = job.id

    async with session_factory() as s:
        claimed = await queue.claim_next(s)
        assert claimed is not None and claimed.id == job_id
        assert claimed.status == "running" and claimed.attempts == 1
        await handle_noop(s, claimed)
        await queue.mark_done(s, claimed)
        await s.commit()

    # Queue is now empty.
    async with session_factory() as s:
        assert await queue.claim_next(s) is None


async def test_failure_backoff_then_park(session_factory):
    async with session_factory() as s:
        job = await queue.enqueue(s, type="noop")
        await s.commit()
        job_id = job.id

    # Exhaust the attempt budget; the job ends parked as 'failed'.
    for _ in range(10):
        async with session_factory() as s:
            claimed = await queue.claim_next(s)
            if claimed is None:
                # Backoff pushed run_after into the future; force it ready for the test.
                from datetime import datetime, timezone

                from app.models.ops import Job

                j = await s.get(Job, job_id)
                if j.status == "failed":
                    break
                j.run_after = datetime.now(timezone.utc)
                await s.commit()
                continue
            await queue.mark_failed(s, claimed, "boom")
            await s.commit()

    async with session_factory() as s:
        from app.models.ops import Job

        j = await s.get(Job, job_id)
        assert j.status == "failed"
        assert j.last_error == "boom"
