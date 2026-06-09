"""Write stage: upsert the resolved data into the core CRM layer.

Creates/updates the ``interaction`` (carrying its mandatory backpointer to the raw row),
its participants, and any action items, then refreshes each participant's
``last_interaction_at`` (which drives reconnect nudges). Idempotent via the unique
constraints on ``(raw_table, raw_id)`` and ``(interaction, person, role)``.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.core import ActionItem, Interaction, InteractionParticipant, Person
from app.pipeline.resolve import ResolvedParticipant
from app.schemas.extraction import ExtractionResult


async def write_interaction(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    owner_user_id: uuid.UUID | None,
    raw_table: str,
    raw_id: uuid.UUID,
    interaction_type: str,
    occurred_at: datetime | None,
    subject: str | None,
    extraction: ExtractionResult,
    participants: list[ResolvedParticipant],
) -> Interaction:
    interaction = (
        await session.execute(
            select(Interaction).where(
                Interaction.workspace_id == workspace_id,
                Interaction.raw_table == raw_table,
                Interaction.raw_id == raw_id,
            )
        )
    ).scalar_one_or_none()

    if interaction is None:
        interaction = Interaction(
            workspace_id=workspace_id,
            owner_user_id=owner_user_id,
            type=interaction_type,
            raw_table=raw_table,
            raw_id=raw_id,
        )
        session.add(interaction)

    interaction.occurred_at = occurred_at
    interaction.subject = subject
    interaction.summary = extraction.summary
    interaction.sentiment = extraction.sentiment
    interaction.topics = {"topics": extraction.topics}
    await session.flush()

    # Participants (idempotent insert).
    for p in participants:
        await session.execute(
            pg_insert(InteractionParticipant)
            .values(
                workspace_id=workspace_id,
                interaction_id=interaction.id,
                person_id=p.person_id,
                role=p.role,
            )
            .on_conflict_do_nothing(
                index_elements=["interaction_id", "person_id", "role"]
            )
        )

    # Action items. Assignee resolution from a bare name is deferred (never auto-create
    # a person from a spoken/written name), so assignee_person_id stays null for now.
    if not await _action_items_exist(session, interaction.id):
        for item in extraction.action_items:
            session.add(
                ActionItem(
                    workspace_id=workspace_id,
                    owner_user_id=owner_user_id,
                    interaction_id=interaction.id,
                    description=item.description,
                    due_date=item.due_date,
                    status="open",
                )
            )

    # Refresh last_interaction_at for each participant.
    if occurred_at is not None:
        for p in participants:
            person = await session.get(Person, p.person_id)
            if person and (person.last_interaction_at is None or person.last_interaction_at < occurred_at):
                person.last_interaction_at = occurred_at

    await session.flush()
    return interaction


async def _action_items_exist(session: AsyncSession, interaction_id: uuid.UUID) -> bool:
    found = (
        await session.execute(
            select(ActionItem.id).where(ActionItem.interaction_id == interaction_id).limit(1)
        )
    ).first()
    return found is not None
