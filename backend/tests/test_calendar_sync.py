"""Calendar cursor-recovery + attendee-resolution tests (DB-backed).

Covers the 410 (syncToken expired) -> full re-sync path with a fake client, and the
process pipeline that resolves a meeting's attendees into the candidate set Phase 4
uses for transcript-speaker resolution.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select

from app.integrations.calendar import SyncTokenExpired, parse_event
from app.jobs import calendar_jobs
from app.models.core import Interaction, InteractionParticipant, Person
from app.models.ops import Job, SyncCursor
from app.models.raw import RawCalendarEvent
from app.models.tenancy import AppUser, Workspace
from app.pipeline.resolve import resolve_calendar_participants
from app.pipeline.write import write_interaction
from app.integrations.anthropic_client import extract
from tests.conftest import requires_db

pytestmark = requires_db


def _event() -> dict:
    return {
        "id": "evt-1",
        "status": "confirmed",
        "summary": "Design review",
        "description": "Walk the mocks",
        "start": {"dateTime": "2026-06-08T10:00:00+00:00"},
        "organizer": {"email": "jane@acme.com", "displayName": "Jane Doe"},
        "attendees": [
            {"email": "jane@acme.com", "displayName": "Jane Doe", "organizer": True},
            {"email": "bob@beta.io", "displayName": "Bob"},
        ],
    }


class FakeCalendarClient:
    """Incremental (sync_token set) 410s; full sync returns one event + a fresh token."""

    def __init__(self, *_a, **_k):
        pass

    async def list_events(self, *, calendar_id="primary", sync_token=None, page_token=None, time_min=None):
        if sync_token:
            raise SyncTokenExpired(sync_token)
        return {"items": [_event()], "nextSyncToken": "fresh-token-2"}


async def _seed(session):
    ws = Workspace(name="T")
    session.add(ws)
    await session.flush()
    user = AppUser(workspace_id=ws.id, email="me@acme.com", google_tokens={"access_token": "x"})
    session.add(user)
    await session.flush()
    return ws, user


async def test_expired_sync_token_triggers_full_resync(session_factory, monkeypatch):
    monkeypatch.setattr(calendar_jobs, "CalendarClient", FakeCalendarClient)

    async def _tok(_s, _u):
        return "t"

    monkeypatch.setattr(calendar_jobs, "get_access_token", _tok)

    async with session_factory() as session:
        ws, user = await _seed(session)
        session.add(
            SyncCursor(workspace_id=ws.id, source="calendar", resource_id="primary", sync_token="stale")
        )
        await session.flush()
        job = Job(type="calendar.sync", payload={"user_id": str(user.id)}, workspace_id=ws.id)
        session.add(job)
        await session.flush()

        await calendar_jobs.handle_calendar_sync(session, job)
        await session.commit()

        assert (await session.execute(select(func.count()).select_from(RawCalendarEvent))).scalar_one() == 1
        cursor = (
            await session.execute(select(SyncCursor).where(SyncCursor.source == "calendar"))
        ).scalar_one()
        assert cursor.sync_token == "fresh-token-2"
        assert cursor.last_full_sync_at is not None
        proc = (await session.execute(select(Job).where(Job.type == "calendar.process"))).scalars().all()
        assert len(proc) == 1


async def test_calendar_process_resolves_attendees(session_factory):
    async with session_factory() as session:
        ws, user = await _seed(session)
        raw = RawCalendarEvent(
            workspace_id=ws.id, gcal_event_id="evt-1", calendar_id="primary",
            payload=_event(), ingested_at=datetime.now(timezone.utc),
        )
        session.add(raw)
        await session.flush()

        parsed = parse_event(raw.payload)
        extraction = await extract(subject=parsed.summary, body=parsed.description or "")
        participants = await resolve_calendar_participants(
            session, raw_event=raw, parsed=parsed, owner_user_id=user.id
        )
        await write_interaction(
            session, workspace_id=ws.id, owner_user_id=user.id, raw_table="raw_calendar_event",
            raw_id=raw.id, interaction_type="meeting", occurred_at=parsed.occurred_at,
            subject=parsed.summary, extraction=extraction, participants=participants,
        )
        await session.commit()

        # Two people resolved (jane, bob); a single meeting interaction.
        assert (await session.execute(select(func.count()).select_from(Person))).scalar_one() == 2
        meeting = (await session.execute(select(Interaction))).scalar_one()
        assert meeting.type == "meeting"

        # The attendee candidate set is queryable from the meeting interaction.
        roles = (
            await session.execute(
                select(InteractionParticipant.role).where(
                    InteractionParticipant.interaction_id == meeting.id
                )
            )
        ).scalars().all()
        assert "attendee" in roles and "organizer" in roles
