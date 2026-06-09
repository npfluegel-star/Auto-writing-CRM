"""Merge-confirm queue API — the human-confirm loop (treated as core, not polish).

Lists pending duplicate-person candidates with both sides' details, and lets the user
confirm (perform a reversible merge), reject (suppress re-suggestion), or undo a prior
merge. Scoped to the current user's workspace.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.security import get_current_user
from app.jobs import queue
from app.models.core import MergeCandidate, MergeEvent, Person
from app.models.tenancy import AppUser
from app.resolution.merge import choose_survivor, merge_persons, unmerge

router = APIRouter(prefix="/api", tags=["merge"])


async def _person_brief(session: AsyncSession, person_id: uuid.UUID) -> dict:
    p = await session.get(Person, person_id)
    return {
        "id": str(person_id),
        "display_name": p.display_name if p else None,
        "primary_email": p.primary_email if p else None,
    }


@router.get("/merge-candidates")
async def list_candidates(
    user: AppUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    rows = (
        await session.execute(
            select(MergeCandidate)
            .where(MergeCandidate.workspace_id == user.workspace_id, MergeCandidate.status == "pending")
            .order_by(desc(MergeCandidate.score))
            .limit(200)
        )
    ).scalars().all()
    return [
        {
            "id": str(c.id),
            "score": c.score,
            "signals": c.signals,
            "person_low": await _person_brief(session, c.person_low_id),
            "person_high": await _person_brief(session, c.person_high_id),
        }
        for c in rows
    ]


@router.post("/merge-candidates/{candidate_id}/confirm")
async def confirm_candidate(
    candidate_id: uuid.UUID,
    surviving_id: uuid.UUID | None = Body(default=None, embed=True),
    user: AppUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    cand = await session.get(MergeCandidate, candidate_id)
    if cand is None or cand.workspace_id != user.workspace_id:
        raise HTTPException(status_code=404, detail="Candidate not found")
    if cand.status != "pending":
        raise HTTPException(status_code=409, detail=f"Candidate already {cand.status}")

    if surviving_id is None:
        surviving, merged = await choose_survivor(session, cand.person_low_id, cand.person_high_id)
    elif surviving_id in (cand.person_low_id, cand.person_high_id):
        surviving = surviving_id
        merged = cand.person_high_id if surviving_id == cand.person_low_id else cand.person_low_id
    else:
        raise HTTPException(status_code=400, detail="surviving_id must be one of the pair")

    event = await merge_persons(
        session, workspace_id=user.workspace_id, surviving_id=surviving, merged_id=merged,
        reason="confirmed via merge queue", decided_by=str(user.id), signals=cand.signals,
    )
    cand.status = "confirmed"
    cand.merge_event_id = event.id
    await session.commit()
    return {"status": "confirmed", "merge_event_id": str(event.id), "surviving_id": str(surviving)}


@router.post("/merge-candidates/{candidate_id}/reject")
async def reject_candidate(
    candidate_id: uuid.UUID,
    user: AppUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    cand = await session.get(MergeCandidate, candidate_id)
    if cand is None or cand.workspace_id != user.workspace_id:
        raise HTTPException(status_code=404, detail="Candidate not found")
    cand.status = "rejected"
    await session.commit()
    return {"status": "rejected"}


@router.post("/merges/{merge_event_id}/undo")
async def undo_merge(
    merge_event_id: uuid.UUID,
    user: AppUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    event = await session.get(MergeEvent, merge_event_id)
    if event is None or event.workspace_id != user.workspace_id:
        raise HTTPException(status_code=404, detail="Merge not found")
    await unmerge(session, merge_event_id=merge_event_id)
    # Reopen the candidate (if any) so it can be reviewed again.
    cand = (
        await session.execute(
            select(MergeCandidate).where(MergeCandidate.merge_event_id == merge_event_id)
        )
    ).scalar_one_or_none()
    if cand is not None:
        cand.status = "pending"
        cand.merge_event_id = None
    await session.commit()
    return {"status": "undone"}


@router.post("/resolution/scan")
async def trigger_scan(
    auto_merge: bool = Body(default=True, embed=True),
    user: AppUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    job = await queue.enqueue(
        session, type="resolution.scan",
        payload={"workspace_id": str(user.workspace_id), "auto_merge": auto_merge},
        workspace_id=user.workspace_id,
    )
    await session.commit()
    return {"enqueued": "resolution.scan", "job_id": str(job.id)}
