"""Phase 6 surfacing APIs: semantic search, reconnect nudges, action items, intros.

All workspace-scoped. Reads exclude merged people.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy import asc, desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import get_session
from app.core.security import get_current_user
from app.integrations.embeddings import embed_query
from app.models.core import (
    ActionItem,
    DocumentEmbedding,
    Interaction,
    InteractionParticipant,
    Intro,
    Person,
)
from app.models.tenancy import AppUser

router = APIRouter(prefix="/api", tags=["intelligence"])


# --------------------------------------------------------------------------- #
# Semantic search over raw content
# --------------------------------------------------------------------------- #
@router.post("/search")
async def search(
    query: str = Body(..., embed=True),
    k: int = Body(default=10, embed=True),
    user: AppUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    if not query.strip():
        return []
    qvec = await embed_query(query)
    distance = DocumentEmbedding.embedding.cosine_distance(qvec)
    rows = (
        await session.execute(
            select(DocumentEmbedding, distance.label("distance"))
            .where(DocumentEmbedding.workspace_id == user.workspace_id)
            .order_by(asc("distance"))
            .limit(max(1, min(k, 50)))
        )
    ).all()

    results = []
    for doc, dist in rows:
        interaction = (
            await session.execute(
                select(Interaction).where(
                    Interaction.workspace_id == user.workspace_id,
                    Interaction.raw_table == doc.raw_table,
                    Interaction.raw_id == doc.raw_id,
                )
            )
        ).scalar_one_or_none()
        results.append(
            {
                "score": round(1.0 - float(dist), 4),  # cosine similarity
                "snippet": doc.content[:400],
                "source": doc.raw_table,
                "interaction": None
                if interaction is None
                else {
                    "id": str(interaction.id),
                    "type": interaction.type,
                    "subject": interaction.subject,
                    "summary": interaction.summary,
                    "occurred_at": interaction.occurred_at.isoformat() if interaction.occurred_at else None,
                },
            }
        )
    return results


# --------------------------------------------------------------------------- #
# Reconnect nudges
# --------------------------------------------------------------------------- #
@router.get("/nudges")
async def nudges(
    days: int | None = None,
    user: AppUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    threshold_days = days or settings.nudge_default_days
    cutoff = datetime.now(timezone.utc) - timedelta(days=threshold_days)

    strength = (
        select(InteractionParticipant.person_id, func.count().label("strength"))
        .group_by(InteractionParticipant.person_id)
        .subquery()
    )
    rows = (
        await session.execute(
            select(Person, strength.c.strength)
            .outerjoin(strength, strength.c.person_id == Person.id)
            .where(
                Person.workspace_id == user.workspace_id,
                Person.merged_into_id.is_(None),
                Person.last_interaction_at.isnot(None),
                Person.last_interaction_at < cutoff,
            )
            .order_by(asc(Person.last_interaction_at))
            .limit(100)
        )
    ).all()
    return [
        {
            "id": str(p.id),
            "display_name": p.display_name,
            "primary_email": p.primary_email,
            "last_interaction_at": p.last_interaction_at.isoformat() if p.last_interaction_at else None,
            "days_since": (datetime.now(timezone.utc) - p.last_interaction_at).days,
            "strength": int(s or 0),
        }
        for (p, s) in rows
    ]


# --------------------------------------------------------------------------- #
# Action items (Loop tracker)
# --------------------------------------------------------------------------- #
@router.get("/action-items")
async def list_action_items(
    status: str = "open",
    user: AppUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    rows = (
        await session.execute(
            select(ActionItem)
            .where(ActionItem.workspace_id == user.workspace_id, ActionItem.status == status)
            .order_by(desc(ActionItem.created_at))
            .limit(200)
        )
    ).scalars().all()
    out = []
    for ai in rows:
        subject = None
        if ai.interaction_id:
            interaction = await session.get(Interaction, ai.interaction_id)
            subject = interaction.subject if interaction else None
        out.append(
            {
                "id": str(ai.id),
                "description": ai.description,
                "due_date": ai.due_date.isoformat() if ai.due_date else None,
                "status": ai.status,
                "interaction_subject": subject,
            }
        )
    return out


@router.patch("/action-items/{item_id}")
async def update_action_item(
    item_id: uuid.UUID,
    status: str = Body(..., embed=True),
    user: AppUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    ai = await session.get(ActionItem, item_id)
    if ai is None or ai.workspace_id != user.workspace_id:
        raise HTTPException(status_code=404, detail="Action item not found")
    if status not in ("open", "done", "dismissed"):
        raise HTTPException(status_code=400, detail="invalid status")
    ai.status = status
    await session.commit()
    return {"id": str(ai.id), "status": ai.status}


# --------------------------------------------------------------------------- #
# Favor / intro tracker
# --------------------------------------------------------------------------- #
@router.get("/intros")
async def list_intros(
    user: AppUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    rows = (
        await session.execute(
            select(Intro)
            .where(Intro.workspace_id == user.workspace_id)
            .order_by(desc(Intro.created_at))
            .limit(200)
        )
    ).scalars().all()

    async def _name(pid: uuid.UUID | None) -> str | None:
        if pid is None:
            return None
        p = await session.get(Person, pid)
        return (p.display_name or p.primary_email) if p else None

    return [
        {
            "id": str(i.id),
            "from": await _name(i.from_person_id),
            "to": await _name(i.to_person_id),
            "note": i.note,
            "status": i.status,
        }
        for i in rows
    ]


@router.post("/intros")
async def create_intro(
    from_person_id: uuid.UUID | None = Body(default=None, embed=True),
    to_person_id: uuid.UUID | None = Body(default=None, embed=True),
    note: str | None = Body(default=None, embed=True),
    user: AppUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    intro = Intro(
        workspace_id=user.workspace_id, owner_user_id=user.id,
        from_person_id=from_person_id, to_person_id=to_person_id, note=note, status="open",
    )
    session.add(intro)
    await session.commit()
    return {"id": str(intro.id), "status": intro.status}


@router.patch("/intros/{intro_id}")
async def update_intro(
    intro_id: uuid.UUID,
    status: str | None = Body(default=None, embed=True),
    note: str | None = Body(default=None, embed=True),
    user: AppUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    intro = await session.get(Intro, intro_id)
    if intro is None or intro.workspace_id != user.workspace_id:
        raise HTTPException(status_code=404, detail="Intro not found")
    if status is not None:
        intro.status = status
    if note is not None:
        intro.note = note
    await session.commit()
    return {"id": str(intro.id), "status": intro.status}
