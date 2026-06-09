"""Worker process: drains the Postgres job queue.

Run as its own Railway service: ``python -m app.jobs.worker``. The loop claims one job
at a time, dispatches it to its registered handler inside a transaction, and commits on
success or records a backed-off retry on failure. When the queue is idle it sleeps for
``WORKER_POLL_INTERVAL_SECONDS`` before polling again.
"""

from __future__ import annotations

import asyncio
import logging
import signal

from app.core.config import settings
from app.core.db import SessionLocal

# Importing handler modules registers them as a side effect.
from app.jobs import (  # noqa: F401
    calendar_jobs,
    email_jobs,
    embedding_jobs,
    handlers,
    recall_jobs,
    resolution_jobs,
)
from app.jobs import queue
from app.jobs.registry import get_handler, registered_types

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("crm.worker")

_shutdown = asyncio.Event()


def _install_signal_handlers(loop: asyncio.AbstractEventLoop) -> None:
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _shutdown.set)
        except NotImplementedError:  # pragma: no cover - non-unix
            pass


async def _process_one() -> bool:
    """Claim and run a single job. Returns True if a job was processed, else False.

    Each job uses its own session/transaction so a handler failure never poisons the
    claim of the next job.
    """
    async with SessionLocal() as session:
        job = await queue.claim_next(session)
        if job is None:
            await session.commit()
            return False
        # Commit the claim immediately so the row is visibly 'running' and the lock is
        # released; the handler then runs in a fresh transaction.
        await session.commit()

    async with SessionLocal() as session:
        job = await session.get(type(job), job.id)
        handler = get_handler(job.type)
        if handler is None:
            await queue.mark_failed(session, job, f"no handler for job type {job.type!r}")
            await session.commit()
            logger.error("No handler for job type %s", job.type)
            return True
        try:
            await handler(session, job)
            await queue.mark_done(session, job)
            await session.commit()
        except Exception as exc:  # noqa: BLE001 - we want to record any handler failure
            await session.rollback()
            async with SessionLocal() as fail_session:
                job = await fail_session.get(type(job), job.id)
                await queue.mark_failed(fail_session, job, repr(exc))
                await fail_session.commit()
            logger.exception("Job %s (%s) failed", job.id, job.type)
        return True


async def run() -> None:
    loop = asyncio.get_running_loop()
    _install_signal_handlers(loop)
    logger.info("Worker started. Registered job types: %s", registered_types())

    while not _shutdown.is_set():
        try:
            processed = await _process_one()
        except Exception:  # noqa: BLE001 - keep the loop alive on unexpected errors
            logger.exception("Unexpected error in worker loop")
            processed = False

        if not processed:
            try:
                await asyncio.wait_for(
                    _shutdown.wait(), timeout=settings.worker_poll_interval_seconds
                )
            except asyncio.TimeoutError:
                pass

    logger.info("Worker shutting down")


if __name__ == "__main__":
    asyncio.run(run())
