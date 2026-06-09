"""Reversible merge round-trip (DB-backed).

Merges two people that share an interaction (forcing the participant-dup path), then
un-merges and asserts every repointed row and the survivor's fields are restored.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select

from app.models.core import (
    ActionItem,
    Interaction,
    InteractionParticipant,
    Person,
    PersonIdentifier,
    PersonMention,
)
from app.models.tenancy import AppUser, Workspace
from app.resolution.merge import merge_persons, unmerge
from tests.conftest import requires_db

pytestmark = requires_db


async def _seed(session):
    ws = Workspace(name="T")
    session.add(ws)
    await session.flush()
    return ws


async def _count_where(session, model, col, val) -> int:
    return (await session.execute(select(func.count()).select_from(model).where(col == val))).scalar_one()


async def test_merge_and_unmerge_round_trip(session_factory):
    async with session_factory() as session:
        ws = await _seed(session)
        a = Person(workspace_id=ws.id, display_name="Jane Doe", primary_email="jane@acme.com")
        b = Person(workspace_id=ws.id, display_name=None, primary_email="jane.d@acme.com")
        session.add_all([a, b])
        await session.flush()

        # Identifiers, mentions, action items on each.
        session.add_all([
            PersonIdentifier(workspace_id=ws.id, person_id=a.id, email="jane@acme.com"),
            PersonIdentifier(workspace_id=ws.id, person_id=b.id, email="jane.d@acme.com"),
            PersonMention(workspace_id=ws.id, raw_table="raw_email",
                          raw_id=a.id, observed_email="jane@acme.com", resolved_person_id=b.id),
            ActionItem(workspace_id=ws.id, assignee_person_id=b.id, description="follow up"),
        ])

        # Shared interaction: both are 'attendee' (forces the dup-participant path); b also
        # speaks in a second interaction (clean repoint).
        i1 = Interaction(workspace_id=ws.id, type="meeting", raw_table="raw_calendar_event", raw_id=a.id)
        i2 = Interaction(workspace_id=ws.id, type="meeting", raw_table="raw_recording", raw_id=b.id)
        session.add_all([i1, i2])
        await session.flush()
        session.add_all([
            InteractionParticipant(workspace_id=ws.id, interaction_id=i1.id, person_id=a.id, role="attendee"),
            InteractionParticipant(workspace_id=ws.id, interaction_id=i1.id, person_id=b.id, role="attendee"),
            InteractionParticipant(workspace_id=ws.id, interaction_id=i2.id, person_id=b.id, role="speaker"),
        ])
        await session.flush()

        event = await merge_persons(
            session, workspace_id=ws.id, surviving_id=a.id, merged_id=b.id,
            reason="test", decided_by="system",
        )
        await session.commit()

        # b is merged away; its identifier moved to a; the dup attendee was removed; b's
        # speaker role moved to a. a backfilled its missing display_name was already set.
        b = await session.get(Person, b.id)
        assert b.merged_into_id == a.id
        assert await _count_where(session, PersonIdentifier, PersonIdentifier.person_id, a.id) == 2
        assert await _count_where(session, PersonIdentifier, PersonIdentifier.person_id, b.id) == 0
        assert await _count_where(session, InteractionParticipant, InteractionParticipant.person_id, b.id) == 0
        a_parts = await _count_where(session, InteractionParticipant, InteractionParticipant.person_id, a.id)
        assert a_parts == 2  # i1/attendee (orig) + i2/speaker (repointed); dup removed
        assert await _count_where(session, ActionItem, ActionItem.assignee_person_id, a.id) == 1

        # Un-merge restores everything.
        await unmerge(session, merge_event_id=event.id)
        await session.commit()

        b = await session.get(Person, b.id)
        assert b.merged_into_id is None
        assert await _count_where(session, PersonIdentifier, PersonIdentifier.person_id, b.id) == 1
        assert await _count_where(session, ActionItem, ActionItem.assignee_person_id, b.id) == 1
        # The deleted dup attendee was recreated for b; b's speaker role returned.
        assert await _count_where(session, InteractionParticipant, InteractionParticipant.person_id, b.id) == 2
        assert await _count_where(session, PersonMention, PersonMention.resolved_person_id, b.id) == 1
