"""Built-in job handlers.

Phase 1 ships a single ``noop`` handler used to prove the queue end-to-end (enqueue ->
claim -> run -> done). Ingest/extract/resolve/write handlers are added in later phases
and registered here (or in their integration modules, imported from this package).
"""

from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.jobs.registry import register
from app.models.ops import Job

logger = logging.getLogger("crm.jobs")


@register("noop")
async def handle_noop(session: AsyncSession, job: Job) -> None:
    """Do nothing but log — a smoke test for the queue/worker loop."""
    logger.info("noop job %s ran with payload=%s", job.id, job.payload)
