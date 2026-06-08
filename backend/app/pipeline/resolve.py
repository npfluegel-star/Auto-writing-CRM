"""Resolution stage: turn observed addresses into canonical people/orgs.

For each observed address we record an append-only ``person_mention`` (the observation),
then resolve it via the deterministic email anchor and log a ``resolution_decision``.
Addresses without an email (display-name only) are recorded as unresolved mentions and
never auto-create a person — that is the human-confirm queue's job in Phase 5.

The stage is idempotent: mentions are found-or-created on
``(raw_table, raw_id, role, observed_email)`` and an already-resolved mention is left
alone, so retries and reprocessing do not duplicate work. The same machinery serves any
source (email today, calendar/transcripts later) via :func:`resolve_addresses`.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.calendar import ParsedCalendarEvent
from app.integrations.gmail import ParsedEmail
from app.models.core import PersonMention, ResolutionDecision
from app.models.raw import RawCalendarEvent, RawEmail
from app.resolution.deterministic import get_or_create_person
from app.resolution.normalize import normalize_email

# An observed address to resolve: (role, observed_name, observed_email).
Address = tuple[str, str | None, str | None]


@dataclass
class ResolvedParticipant:
    person_id: uuid.UUID
    role: str


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _get_or_create_mention(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    raw_table: str,
    raw_id: uuid.UUID,
    role: str,
    observed_name: str | None,
    observed_email: str | None,
) -> PersonMention:
    stmt = select(PersonMention).where(
        PersonMention.workspace_id == workspace_id,
        PersonMention.raw_table == raw_table,
        PersonMention.raw_id == raw_id,
        PersonMention.role == role,
        PersonMention.observed_email == observed_email,
    )
    mention = (await session.execute(stmt)).scalars().first()
    if mention is not None:
        return mention
    mention = PersonMention(
        workspace_id=workspace_id,
        raw_table=raw_table,
        raw_id=raw_id,
        role=role,
        observed_name=observed_name,
        observed_email=observed_email,
    )
    session.add(mention)
    await session.flush()
    return mention


async def resolve_addresses(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    raw_table: str,
    raw_id: uuid.UUID,
    addresses: list[Address],
    owner_user_id: uuid.UUID | None,
) -> list[ResolvedParticipant]:
    """Record mentions for every address and resolve the email-anchored ones."""
    participants: dict[tuple[uuid.UUID, str], ResolvedParticipant] = {}

    for role, name, email in addresses:
        norm = normalize_email(email)
        mention = await _get_or_create_mention(
            session,
            workspace_id=workspace_id,
            raw_table=raw_table,
            raw_id=raw_id,
            role=role,
            observed_name=name,
            observed_email=norm,
        )

        if norm is None:
            continue  # bare name: unresolved mention, never auto-created

        if mention.resolved_person_id is None:
            result = await get_or_create_person(
                session,
                workspace_id=workspace_id,
                email=norm,
                observed_name=name,
                owner_user_id=owner_user_id,
            )
            mention.resolved_person_id = result.entity_id
            session.add(
                ResolutionDecision(
                    workspace_id=workspace_id,
                    mention_type="person",
                    mention_id=mention.id,
                    entity_id=result.entity_id,
                    method=result.method,
                    signals={"email": norm, "role": role},
                    decided_by="system",
                    decided_at=_now(),
                )
            )
            await session.flush()

        pid = mention.resolved_person_id
        participants[(pid, role)] = ResolvedParticipant(person_id=pid, role=role)

    return list(participants.values())


async def resolve_email_participants(
    session: AsyncSession,
    *,
    raw_email: RawEmail,
    parsed: ParsedEmail,
    owner_user_id: uuid.UUID | None,
) -> list[ResolvedParticipant]:
    """Build the address list for an email and resolve it."""
    addresses: list[Address] = []
    if parsed.from_email or parsed.from_name:
        addresses.append(("sender", parsed.from_name, parsed.from_email))
    addresses += [("recipient", n, e) for (n, e) in parsed.to]
    addresses += [("cc", n, e) for (n, e) in parsed.cc]
    return await resolve_addresses(
        session,
        workspace_id=raw_email.workspace_id,
        raw_table="raw_email",
        raw_id=raw_email.id,
        addresses=addresses,
        owner_user_id=owner_user_id,
    )


async def resolve_calendar_participants(
    session: AsyncSession,
    *,
    raw_event: RawCalendarEvent,
    parsed: ParsedCalendarEvent,
    owner_user_id: uuid.UUID | None,
) -> list[ResolvedParticipant]:
    """Resolve a meeting's organizer + attendees. The resulting attendee participants
    are the bounded candidate set for Phase 4 transcript-speaker resolution."""
    addresses: list[Address] = []
    if parsed.organizer:
        addresses.append(("organizer", parsed.organizer.name, parsed.organizer.email))
    addresses += [("attendee", a.name, a.email) for a in parsed.attendees]
    return await resolve_addresses(
        session,
        workspace_id=raw_event.workspace_id,
        raw_table="raw_calendar_event",
        raw_id=raw_event.id,
        addresses=addresses,
        owner_user_id=owner_user_id,
    )
