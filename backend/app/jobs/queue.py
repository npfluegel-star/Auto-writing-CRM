"""Postgres-backed job queue.

Workers claim a single ready job using ``FOR UPDATE SKIP LOCKED`` so multiple workers
never grab the same row and none block on each other. Failures are retried with
exponential backoff via ``run_after`` until ``WORKER_MAX_ATTEMPTS`` is reached.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.ops import Job


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def enqueue(
    session: AsyncSession,
    *,
    type: str,
    payload: dict | None = None,
    workspace_id: uuid.UUID | None = None,
    run_after: datetime | None = None,
) -> Job:
    """Insert a new queued job. Caller is responsible for committing."""
    job = Job(
        type=type,
        payload=payload or {},
        workspace_id=workspace_id,
        run_after=run_after or _now(),
        status="queued",
    )
    session.add(job)
    await session.flush()
    return job


async def claim_next(session: AsyncSession) -> Job | None:
    """Atomically claim the next ready job, or return None if the queue is idle.

    Selects the oldest ``queued`` job whose ``run_after`` has passed, locking the row
    and skipping any already locked by another worker, then marks it ``running``.
    """
    stmt = (
        select(Job)
        .where(Job.status == "queued", Job.run_after <= _now())
        .order_by(Job.run_after.asc())
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    result = await session.execute(stmt)
    job = result.scalar_one_or_none()
    if job is None:
        return None

    job.status = "running"
    job.locked_at = _now()
    job.attempts += 1
    await session.flush()
    return job


async def mark_done(session: AsyncSession, job: Job) -> None:
    job.status = "done"
    job.finished_at = _now()
    job.last_error = None
    await session.flush()


async def mark_failed(session: AsyncSession, job: Job, error: str) -> None:
    """Record a failure. Reschedule with exponential backoff, or park as failed once
    the attempt budget is exhausted."""
    job.last_error = error[:4000]
    if job.attempts >= settings.worker_max_attempts:
        job.status = "failed"
        job.finished_at = _now()
    else:
        # Backoff: 2s, 4s, 8s, 16s, ... capped at 10 minutes.
        delay = min(2 ** job.attempts, 600)
        job.status = "queued"
        job.locked_at = None
        job.run_after = _now() + timedelta(seconds=delay)
    await session.flush()
