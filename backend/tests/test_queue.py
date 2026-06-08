"""Job-queue smoke tests.

Require a real Postgres (the schema uses JSONB/UUID/CITEXT and ``FOR UPDATE SKIP
LOCKED``). Set ``TEST_DATABASE_URL`` to run them; otherwise they are skipped.
"""

from __future__ import annotations

from app.jobs import queue
from app.jobs.handlers import handle_noop
from tests.conftest import requires_db

pytestmark = requires_db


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
