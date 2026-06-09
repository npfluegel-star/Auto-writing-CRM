"""People read API — the UI's window onto the core CRM layer.

Workspace-visible per the locked visibility decision: results are scoped to the current
user's workspace, not filtered to rows they personally own.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.security import get_current_user
from app.models.core import (
    Interaction,
    InteractionParticipant,
    Organization,
    Person,
    PersonIdentifier,
)
from app.models.tenancy import AppUser

router = APIRouter(prefix="/api/people", tags=["people"])


@router.get("")
async def list_people(
    user: AppUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    rows = (
        await session.execute(
            select(Person, Organization.name)
            .outerjoin(Organization, Person.organization_id == Organization.id)
            .where(Person.workspace_id == user.workspace_id, Person.merged_into_id.is_(None))
            .order_by(desc(Person.last_interaction_at).nulls_last())
            .limit(500)
        )
    ).all()
    return [
        {
            "id": str(p.id),
            "display_name": p.display_name,
            "primary_email": p.primary_email,
            "organization": org_name,
            "last_interaction_at": p.last_interaction_at.isoformat() if p.last_interaction_at else None,
        }
        for (p, org_name) in rows
    ]


@router.get("/{person_id}")
async def get_person(
    person_id: uuid.UUID,
    user: AppUser = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    person = await session.get(Person, person_id)
    if person is None or person.workspace_id != user.workspace_id:
        raise HTTPException(status_code=404, detail="Person not found")

    org_name = None
    if person.organization_id:
        org = await session.get(Organization, person.organization_id)
        org_name = org.name if org else None

    emails = (
        await session.execute(
            select(PersonIdentifier.email).where(PersonIdentifier.person_id == person.id)
        )
    ).scalars().all()

    interactions = (
        await session.execute(
            select(Interaction, InteractionParticipant.role)
            .join(InteractionParticipant, InteractionParticipant.interaction_id == Interaction.id)
            .where(InteractionParticipant.person_id == person.id)
            .order_by(desc(Interaction.occurred_at).nulls_last())
            .limit(200)
        )
    ).all()

    return {
        "id": str(person.id),
        "display_name": person.display_name,
        "primary_email": person.primary_email,
        "organization": org_name,
        "emails": list(emails),
        "last_interaction_at": person.last_interaction_at.isoformat() if person.last_interaction_at else None,
        "interactions": [
            {
                "id": str(i.id),
                "type": i.type,
                "role": role,
                "subject": i.subject,
                "summary": i.summary,
                "sentiment": i.sentiment,
                "occurred_at": i.occurred_at.isoformat() if i.occurred_at else None,
            }
            for (i, role) in interactions
        ],
    }
