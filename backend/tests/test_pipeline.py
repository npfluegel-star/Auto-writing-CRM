"""End-to-end pipeline tests (DB-backed): extract -> resolve -> write.

Proves the email vertical slice without network: synthetic raw email in, resolved
people/orgs + interaction + participants + audit decisions out, with deterministic
email anchoring, free-mail org skipping, and idempotent reprocessing.
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone

from sqlalchemy import func, select

from app.integrations.anthropic_client import extract
from app.integrations.gmail import parse_message
from app.models.core import (
    Interaction,
    InteractionParticipant,
    Organization,
    Person,
    PersonIdentifier,
    ResolutionDecision,
)
from app.models.raw import RawEmail
from app.models.tenancy import AppUser, Workspace
from app.pipeline.resolve import resolve_email_participants
from app.pipeline.write import write_interaction
from tests.conftest import requires_db

pytestmark = requires_db


def _b64(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode()).decode()


def _message() -> dict:
    return {
        "id": "msg-1",
        "threadId": "thr-1",
        "historyId": "999",
        "internalDate": "1700000000000",
        "snippet": "kickoff",
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [
                {"name": "From", "value": '"Jane Doe" <jane@acme.com>'},
                {"name": "To", "value": "carol@acme.com, Bob <bob@beta.io>"},
                {"name": "Cc", "value": "dave@gmail.com"},
                {"name": "Subject", "value": "Project kickoff"},
            ],
            "parts": [{"mimeType": "text/plain", "body": {"data": _b64("Let's begin.")}}],
        },
    }


async def _seed_ws_user(session) -> tuple[Workspace, AppUser]:
    ws = Workspace(name="Test")
    session.add(ws)
    await session.flush()
    user = AppUser(workspace_id=ws.id, email="me@acme.com", display_name="Me")
    session.add(user)
    await session.flush()
    return ws, user


async def _process(session, ws, user, message) -> None:
    raw = RawEmail(
        workspace_id=ws.id,
        gmail_message_id=message["id"],
        gmail_thread_id=message["threadId"],
        payload=message,
        ingested_at=datetime.now(timezone.utc),
    )
    session.add(raw)
    await session.flush()
    parsed = parse_message(message)
    extraction = await extract(subject=parsed.subject, body=parsed.body_text or "")
    participants = await resolve_email_participants(
        session, raw_email=raw, parsed=parsed, owner_user_id=user.id
    )
    await write_interaction(
        session,
        workspace_id=ws.id,
        owner_user_id=user.id,
        raw_table="raw_email",
        raw_id=raw.id,
        interaction_type="email",
        occurred_at=parsed.occurred_at,
        subject=parsed.subject,
        extraction=extraction,
        participants=participants,
    )
    raw.processed_at = datetime.now(timezone.utc)
    await session.flush()


async def _count(session, model) -> int:
    return (await session.execute(select(func.count()).select_from(model))).scalar_one()


async def test_email_slice_end_to_end(session_factory):
    async with session_factory() as session:
        ws, user = await _seed_ws_user(session)
        await _process(session, ws, user, _message())
        await session.commit()

        # Four distinct people resolved by email.
        assert await _count(session, Person) == 4

        # Org resolution: acme.com + beta.io created; gmail.com (free-mail) skipped.
        org_names = set(
            (await session.execute(select(Organization.name))).scalars().all()
        )
        assert org_names == {"Acme", "Beta"}

        # jane and carol share the Acme org; dave (free-mail) has no org.
        jane = (
            await session.execute(select(Person).where(Person.primary_email == "jane@acme.com"))
        ).scalar_one()
        carol = (
            await session.execute(select(Person).where(Person.primary_email == "carol@acme.com"))
        ).scalar_one()
        dave = (
            await session.execute(select(Person).where(Person.primary_email == "dave@gmail.com"))
        ).scalar_one()
        assert jane.organization_id is not None
        assert jane.organization_id == carol.organization_id
        assert dave.organization_id is None

        # One interaction with the right participants and a refreshed recency.
        assert await _count(session, Interaction) == 1
        assert await _count(session, InteractionParticipant) == 4
        assert jane.last_interaction_at is not None

        # Every resolution was logged.
        assert await _count(session, ResolutionDecision) == 4
        assert await _count(session, PersonIdentifier) == 4


async def test_reprocess_is_idempotent(session_factory):
    async with session_factory() as session:
        ws, user = await _seed_ws_user(session)
        await _process(session, ws, user, _message())
        await session.commit()

        # Re-run the stages against the same raw row (simulating a retry/reprocess).
        raw = (await session.execute(select(RawEmail))).scalar_one()
        parsed = parse_message(raw.payload)
        extraction = await extract(subject=parsed.subject, body="")
        participants = await resolve_email_participants(
            session, raw_email=raw, parsed=parsed, owner_user_id=user.id
        )
        await write_interaction(
            session, workspace_id=ws.id, owner_user_id=user.id, raw_table="raw_email",
            raw_id=raw.id, interaction_type="email", occurred_at=parsed.occurred_at,
            subject=parsed.subject, extraction=extraction, participants=participants,
        )
        await session.commit()

        # No duplication anywhere.
        assert await _count(session, Person) == 4
        assert await _count(session, Interaction) == 1
        assert await _count(session, InteractionParticipant) == 4
        assert await _count(session, ResolutionDecision) == 4
