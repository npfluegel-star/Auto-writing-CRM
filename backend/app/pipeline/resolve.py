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

from datetime import timedelta

from app.integrations.calendar import ParsedCalendarEvent
from app.integrations.gmail import ParsedEmail
from app.integrations.recall import ParsedTranscript
from app.models.core import (
    Interaction,
    InteractionParticipant,
    Person,
    PersonMention,
    ResolutionDecision,
)
from app.models.raw import RawCalendarEvent, RawEmail, RawRecording
from app.resolution.deterministic import get_or_create_person
from app.resolution.normalize import normalize_email, normalize_name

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


async def find_meeting_candidate_set(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    around: datetime | None,
    window: timedelta = timedelta(hours=3),
) -> dict[str, uuid.UUID]:
    """Return ``{normalized_name: person_id}`` of attendees of the calendar meeting
    closest in time to a recording — the bounded candidate set for name-only speakers.

    Names that map to more than one person within the set are dropped (ambiguous), so a
    name-only speaker never resolves to the wrong person.
    """
    if around is None:
        return {}

    interactions = (
        await session.execute(
            select(Interaction).where(
                Interaction.workspace_id == workspace_id,
                Interaction.type == "meeting",
                Interaction.raw_table == "raw_calendar_event",
                Interaction.occurred_at.isnot(None),
                Interaction.occurred_at >= around - window,
                Interaction.occurred_at <= around + window,
            )
        )
    ).scalars().all()
    if not interactions:
        return {}

    # Closest meeting by start time.
    best = min(interactions, key=lambda i: abs((i.occurred_at - around).total_seconds()))

    person_ids = (
        await session.execute(
            select(InteractionParticipant.person_id).where(
                InteractionParticipant.interaction_id == best.id
            )
        )
    ).scalars().all()

    name_to_ids: dict[str, set[uuid.UUID]] = {}
    for pid in person_ids:
        person = await session.get(Person, pid)
        norm = normalize_name(person.display_name) if person else None
        if norm:
            name_to_ids.setdefault(norm, set()).add(pid)

    return {name: next(iter(ids)) for name, ids in name_to_ids.items() if len(ids) == 1}


async def resolve_transcript_speakers(
    session: AsyncSession,
    *,
    raw_recording: RawRecording,
    parsed: ParsedTranscript,
    candidate_set: dict[str, uuid.UUID],
    owner_user_id: uuid.UUID | None,
) -> list[ResolvedParticipant]:
    """Resolve transcript speakers, role ``speaker``.

    Email-anchored speakers resolve deterministically (Recall supplies participant
    emails). Name-only speakers resolve **only** against the bounded calendar-attendee
    candidate set, and only on a unique match — otherwise they stay as unresolved
    mentions for the confirm queue. A bare spoken name never auto-creates a person.
    """
    participants: dict[tuple[uuid.UUID, str], ResolvedParticipant] = {}

    for speaker in parsed.speakers:
        norm_email = normalize_email(speaker.email)
        mention = await _get_or_create_mention(
            session,
            workspace_id=raw_recording.workspace_id,
            raw_table="raw_recording",
            raw_id=raw_recording.id,
            role="speaker",
            observed_name=speaker.name,
            observed_email=norm_email,
        )

        person_id: uuid.UUID | None = mention.resolved_person_id
        method: str | None = None
        signals: dict = {}

        if person_id is None and norm_email:
            result = await get_or_create_person(
                session, workspace_id=raw_recording.workspace_id, email=norm_email,
                observed_name=speaker.name, owner_user_id=owner_user_id,
            )
            person_id, method = result.entity_id, result.method
            signals = {"email": norm_email}
        elif person_id is None and speaker.name:
            match = candidate_set.get(normalize_name(speaker.name) or "")
            if match is not None:
                person_id, method = match, "probabilistic"
                signals = {"name": speaker.name, "candidate_set_size": len(candidate_set)}

        if person_id is not None and method is not None and mention.resolved_person_id is None:
            mention.resolved_person_id = person_id
            session.add(
                ResolutionDecision(
                    workspace_id=raw_recording.workspace_id, mention_type="person",
                    mention_id=mention.id, entity_id=person_id, method=method,
                    signals={**signals, "role": "speaker"}, decided_by="system", decided_at=_now(),
                )
            )
            await session.flush()

        if mention.resolved_person_id is not None:
            participants[(mention.resolved_person_id, "speaker")] = ResolvedParticipant(
                person_id=mention.resolved_person_id, role="speaker"
            )

    return list(participants.values())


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
