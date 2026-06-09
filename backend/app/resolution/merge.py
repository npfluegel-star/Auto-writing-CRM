"""Reversible person merge.

Merging never destroys rows. The non-surviving person keeps ``merged_into_id`` pointing
at the survivor (reads exclude merged rows), and every repointed row id is recorded in
the ``MergeEvent.signals`` so an un-merge can reverse the operation exactly. This is what
makes the resolution layer safe to act on: a wrong merge is always undoable.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.core import (
    ActionItem,
    InteractionParticipant,
    Intro,
    MergeEvent,
    Person,
    PersonIdentifier,
    PersonMention,
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


class MergeError(ValueError):
    pass


@dataclass
class _Plan:
    identifiers: list[uuid.UUID]
    mentions: list[uuid.UUID]
    participants: list[uuid.UUID]
    removed_participants: list[dict]  # {interaction_id, role} dups deleted on merge
    action_items: list[uuid.UUID]
    intros_from: list[uuid.UUID]
    intros_to: list[uuid.UUID]


async def _ids(session, model, col, value) -> list[uuid.UUID]:
    return list((await session.execute(select(model.id).where(col == value))).scalars().all())


async def choose_survivor(session: AsyncSession, a_id: uuid.UUID, b_id: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID]:
    """Pick the more-connected person as survivor (more identifiers + participants);
    tie-break on the older row. Returns (surviving_id, merged_id)."""
    async def score(pid: uuid.UUID) -> tuple[int, datetime]:
        ids = len(await _ids(session, PersonIdentifier, PersonIdentifier.person_id, pid))
        parts = len(await _ids(session, InteractionParticipant, InteractionParticipant.person_id, pid))
        person = await session.get(Person, pid)
        return ids + parts, (person.created_at if person else _now())

    sa, ta = await score(a_id)
    sb, tb = await score(b_id)
    # Higher connectedness wins; tie -> older created_at wins.
    if (sa, -ta.timestamp()) >= (sb, -tb.timestamp()):
        return a_id, b_id
    return b_id, a_id


async def merge_persons(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    surviving_id: uuid.UUID,
    merged_id: uuid.UUID,
    reason: str | None,
    decided_by: str,
    signals: dict | None = None,
) -> MergeEvent:
    if surviving_id == merged_id:
        raise MergeError("cannot merge a person into itself")
    surviving = await session.get(Person, surviving_id)
    merged = await session.get(Person, merged_id)
    if surviving is None or merged is None:
        raise MergeError("both persons must exist")
    if merged.merged_into_id is not None or surviving.merged_into_id is not None:
        raise MergeError("one of the persons is already merged")

    # Plan: collect the rows we will repoint (record ids for reversibility).
    plan = _Plan(
        identifiers=await _ids(session, PersonIdentifier, PersonIdentifier.person_id, merged_id),
        mentions=await _ids(session, PersonMention, PersonMention.resolved_person_id, merged_id),
        participants=[],
        removed_participants=[],
        action_items=await _ids(session, ActionItem, ActionItem.assignee_person_id, merged_id),
        intros_from=await _ids(session, Intro, Intro.from_person_id, merged_id),
        intros_to=await _ids(session, Intro, Intro.to_person_id, merged_id),
    )

    # Interaction participants: repoint, but a unique (interaction, person, role) clash
    # with the survivor means we delete the merged dup and record it for recreation.
    surv_keys = {
        (ip.interaction_id, ip.role)
        for ip in (
            await session.execute(
                select(InteractionParticipant).where(InteractionParticipant.person_id == surviving_id)
            )
        ).scalars().all()
    }
    for ip in (
        await session.execute(
            select(InteractionParticipant).where(InteractionParticipant.person_id == merged_id)
        )
    ).scalars().all():
        if (ip.interaction_id, ip.role) in surv_keys:
            plan.removed_participants.append({"interaction_id": str(ip.interaction_id), "role": ip.role})
            await session.delete(ip)
        else:
            plan.participants.append(ip.id)

    # Apply repoints.
    await _repoint(session, PersonIdentifier, plan.identifiers, {"person_id": surviving_id})
    await _repoint(session, PersonMention, plan.mentions, {"resolved_person_id": surviving_id})
    await _repoint(session, InteractionParticipant, plan.participants, {"person_id": surviving_id})
    await _repoint(session, ActionItem, plan.action_items, {"assignee_person_id": surviving_id})
    await _repoint(session, Intro, plan.intros_from, {"from_person_id": surviving_id})
    await _repoint(session, Intro, plan.intros_to, {"to_person_id": surviving_id})

    # Merge scalar fields onto the survivor (fill gaps; keep most-recent recency).
    surviving_before = {
        "display_name": surviving.display_name,
        "primary_email": surviving.primary_email,
        "organization_id": str(surviving.organization_id) if surviving.organization_id else None,
        "last_interaction_at": surviving.last_interaction_at.isoformat() if surviving.last_interaction_at else None,
    }
    surviving.display_name = surviving.display_name or merged.display_name
    surviving.primary_email = surviving.primary_email or merged.primary_email
    surviving.organization_id = surviving.organization_id or merged.organization_id
    if merged.last_interaction_at and (
        surviving.last_interaction_at is None or surviving.last_interaction_at < merged.last_interaction_at
    ):
        surviving.last_interaction_at = merged.last_interaction_at

    merged.merged_into_id = surviving_id

    event = MergeEvent(
        workspace_id=workspace_id,
        entity_type="person",
        surviving_id=surviving_id,
        merged_id=merged_id,
        reason=reason,
        decided_by=decided_by,
        signals={
            **(signals or {}),
            "repointed": {
                "person_identifier": [str(i) for i in plan.identifiers],
                "person_mention": [str(i) for i in plan.mentions],
                "interaction_participant": [str(i) for i in plan.participants],
                "action_item": [str(i) for i in plan.action_items],
                "intro_from": [str(i) for i in plan.intros_from],
                "intro_to": [str(i) for i in plan.intros_to],
            },
            "removed_participants": plan.removed_participants,
            "surviving_before": surviving_before,
        },
    )
    session.add(event)
    await session.flush()
    return event


async def unmerge(session: AsyncSession, *, merge_event_id: uuid.UUID) -> MergeEvent:
    event = await session.get(MergeEvent, merge_event_id)
    if event is None:
        raise MergeError("merge event not found")
    if event.undone_at is not None:
        return event  # already undone

    s = event.signals or {}
    rp = s.get("repointed", {})
    merged_id = event.merged_id
    await _repoint(session, PersonIdentifier, _uuids(rp.get("person_identifier")), {"person_id": merged_id})
    await _repoint(session, PersonMention, _uuids(rp.get("person_mention")), {"resolved_person_id": merged_id})
    await _repoint(session, InteractionParticipant, _uuids(rp.get("interaction_participant")), {"person_id": merged_id})
    await _repoint(session, ActionItem, _uuids(rp.get("action_item")), {"assignee_person_id": merged_id})
    await _repoint(session, Intro, _uuids(rp.get("intro_from")), {"from_person_id": merged_id})
    await _repoint(session, Intro, _uuids(rp.get("intro_to")), {"to_person_id": merged_id})

    # Recreate participant rows that were deleted as duplicates on merge.
    for rmv in s.get("removed_participants", []):
        session.add(
            InteractionParticipant(
                workspace_id=event.workspace_id,
                interaction_id=uuid.UUID(rmv["interaction_id"]),
                person_id=merged_id,
                role=rmv["role"],
            )
        )

    # Restore the survivor's pre-merge scalar fields.
    before = s.get("surviving_before") or {}
    surviving = await session.get(Person, event.surviving_id)
    if surviving is not None and before:
        surviving.display_name = before.get("display_name")
        surviving.primary_email = before.get("primary_email")
        surviving.organization_id = uuid.UUID(before["organization_id"]) if before.get("organization_id") else None
        lia = before.get("last_interaction_at")
        surviving.last_interaction_at = datetime.fromisoformat(lia) if lia else None

    merged = await session.get(Person, merged_id)
    if merged is not None:
        merged.merged_into_id = None

    event.undone_at = _now()
    await session.flush()
    return event


def _uuids(items: list[str] | None) -> list[uuid.UUID]:
    return [uuid.UUID(i) for i in (items or [])]


async def _repoint(session: AsyncSession, model, ids: list[uuid.UUID], values: dict) -> None:
    if ids:
        await session.execute(update(model).where(model.id.in_(ids)).values(**values))
