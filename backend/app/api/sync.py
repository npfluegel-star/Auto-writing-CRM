"""Manual sync triggers for the logged-in user (the app's "Sync now" actions)."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.security import get_current_user
from app.jobs import queue
from app.models.tenancy import AppUser

router = APIRouter(prefix="/api/sync", tags=["sync"])


@router.post("/gmail")
async def sync_gmail(
    user: AppUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    job = await queue.enqueue(
        session, type="gmail.sync", payload={"user_id": str(user.id)}, workspace_id=user.workspace_id
    )
    await session.commit()
    return {"enqueued": "gmail.sync", "job_id": str(job.id)}


@router.post("/gmail/watch")
async def watch_gmail(
    user: AppUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    job = await queue.enqueue(
        session, type="gmail.watch", payload={"user_id": str(user.id)}, workspace_id=user.workspace_id
    )
    await session.commit()
    return {"enqueued": "gmail.watch", "job_id": str(job.id)}


@router.post("/calendar")
async def sync_calendar(
    user: AppUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    job = await queue.enqueue(
        session, type="calendar.sync", payload={"user_id": str(user.id)}, workspace_id=user.workspace_id
    )
    await session.commit()
    return {"enqueued": "calendar.sync", "job_id": str(job.id)}


@router.post("/calendar/watch")
async def watch_calendar(
    user: AppUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    job = await queue.enqueue(
        session, type="calendar.watch", payload={"user_id": str(user.id)}, workspace_id=user.workspace_id
    )
    await session.commit()
    return {"enqueued": "calendar.watch", "job_id": str(job.id)}
