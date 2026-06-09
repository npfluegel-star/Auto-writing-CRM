"""Developer/diagnostic endpoints.

Used to verify the Phase 1 foundation end-to-end: enqueue a no-op job and inspect the
queue. Disabled in production.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import get_session
from app.jobs import queue
from app.models.ops import Job

router = APIRouter(prefix="/api/dev", tags=["dev"])


def _guard() -> None:
    if settings.is_production:
        raise HTTPException(status_code=404, detail="Not found")


@router.post("/enqueue-noop")
async def enqueue_noop(session: AsyncSession = Depends(get_session)) -> dict:
    """Enqueue a no-op job to smoke-test the worker loop."""
    _guard()
    job = await queue.enqueue(session, type="noop", payload={"hello": "world"})
    await session.commit()
    return {"job_id": str(job.id), "status": job.status}


@router.get("/jobs")
async def list_jobs(session: AsyncSession = Depends(get_session)) -> list[dict]:
    _guard()
    rows = (
        await session.execute(select(Job).order_by(Job.created_at.desc()).limit(50))
    ).scalars().all()
    return [
        {
            "id": str(j.id),
            "type": j.type,
            "status": j.status,
            "attempts": j.attempts,
            "last_error": j.last_error,
        }
        for j in rows
    ]
