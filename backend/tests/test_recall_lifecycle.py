"""Recall meeting lifecycle tests (DB-backed): ingest fan-out, the audio-purge gate,
and transcript-speaker resolution against the calendar-attendee candidate set."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select

from app.jobs import recall_jobs
from app.models.core import (
    Interaction,
    InteractionParticipant,
    Person,
    ResolutionDecision,
)
from app.models.ops import Job
from app.models.raw import RawCalendarEvent, RawRecording
from app.models.tenancy import AppUser, Workspace
from tests.conftest import requires_db

pytestmark = requires_db

MEETING_TIME = datetime(2026, 6, 8, 10, 0, tzinfo=timezone.utc)


async def _seed(session):
    ws = Workspace(name="T")
    session.add(ws)
    await session.flush()
    user = AppUser(workspace_id=ws.id, email="me@acme.com", google_tokens={"access_token": "x"})
    session.add(user)
    await session.flush()
    return ws, user


async def _count(session, model) -> int:
    return (await session.execute(select(func.count()).select_from(model))).scalar_one()


def _job(type_, payload, ws_id):
    return Job(type=type_, payload=payload, workspace_id=ws_id)


async def test_ingest_fans_out_when_transcript_done(session_factory):
    async with session_factory() as session:
        ws, user = await _seed(session)
        job = _job(
            "recall.ingest",
            {
                "recording_id": "rec-1",
                "event": "transcript.done",
                "user_id": str(user.id),
                "transcript": {"segments": [{"speaker": "Bob", "text": "hi"}]},
                "started_at": "2026-06-08T10:30:00Z",
                "title": "Standup",
            },
            ws.id,
        )
        session.add(job)
        await session.flush()

        await recall_jobs.handle_recall_ingest(session, job)
        await session.commit()

        raw = (await session.execute(select(RawRecording))).scalar_one()
        assert raw.transcript_status == "done" and raw.recall_recording_id == "rec-1"
        followups = (
            await session.execute(
                select(Job.type).where(Job.type.in_(["recall.process", "recall.purge_audio"]))
            )
        ).scalars().all()
        assert set(followups) == {"recall.process", "recall.purge_audio"}


async def test_purge_audio_gate(session_factory, monkeypatch):
    # Case A: transcript not done -> never delete.
    async with session_factory() as session:
        ws, user = await _seed(session)
        raw = RawRecording(
            workspace_id=ws.id, recall_recording_id="rec-A", transcript_status="processing",
            transcript=None, ingested_at=datetime.now(timezone.utc),
        )
        session.add(raw)
        await session.flush()
        job = _job("recall.purge_audio", {"raw_recording_id": str(raw.id)}, ws.id)
        session.add(job)
        await session.flush()
        await recall_jobs.handle_recall_purge_audio(session, job)
        await session.commit()
        assert raw.audio_deleted_at is None  # gate held

    # Case B: transcript done + client available -> delete and stamp.
    class FakeRecall:
        def __init__(self, *_a, **_k):
            pass

        async def delete_recording(self, _rid):
            return None

    monkeypatch.setattr(recall_jobs.settings, "recall_api_key", "x")
    monkeypatch.setattr(recall_jobs, "RecallClient", FakeRecall)

    async with session_factory() as session:
        ws, user = await _seed(session)
        raw = RawRecording(
            workspace_id=ws.id, recall_recording_id="rec-B", transcript_status="done",
            transcript={"segments": []}, ingested_at=datetime.now(timezone.utc),
        )
        session.add(raw)
        await session.flush()
        job = _job("recall.purge_audio", {"raw_recording_id": str(raw.id)}, ws.id)
        session.add(job)
        await session.flush()
        await recall_jobs.handle_recall_purge_audio(session, job)
        await session.commit()
        assert raw.audio_deleted_at is not None  # purged after transcript confirmed


async def test_speaker_resolution_against_calendar_candidates(session_factory):
    async with session_factory() as session:
        ws, user = await _seed(session)

        # Seed a calendar meeting with attendee "Jane Doe" (the candidate set).
        cal_raw = RawCalendarEvent(
            workspace_id=ws.id, gcal_event_id="evt-1", calendar_id="primary",
            payload={"id": "evt-1"}, ingested_at=datetime.now(timezone.utc),
        )
        jane = Person(workspace_id=ws.id, display_name="Jane Doe", primary_email="jane@acme.com")
        session.add_all([cal_raw, jane])
        await session.flush()
        meeting = Interaction(
            workspace_id=ws.id, type="meeting", raw_table="raw_calendar_event",
            raw_id=cal_raw.id, occurred_at=MEETING_TIME,
        )
        session.add(meeting)
        await session.flush()
        session.add(
            InteractionParticipant(
                workspace_id=ws.id, interaction_id=meeting.id, person_id=jane.id, role="attendee"
            )
        )

        # A recording near that meeting: name-only Jane (candidate match), email Carol
        # (deterministic), and an unknown name-only speaker (must stay unresolved).
        rec = RawRecording(
            workspace_id=ws.id, recall_recording_id="rec-1", transcript_status="done",
            transcript={
                "segments": [
                    {"speaker": "Jane Doe", "text": "hi"},
                    {"speaker": "Carol", "speaker_email": "carol@acme.com", "text": "hello"},
                    {"speaker": "Mystery Person", "text": "who am i"},
                ]
            },
            meta={"started_at": "2026-06-08T10:30:00Z", "title": "Sync"},
            ingested_at=datetime.now(timezone.utc),
        )
        session.add(rec)
        await session.flush()

        job = _job("recall.process", {"raw_recording_id": str(rec.id), "owner_user_id": str(user.id)}, ws.id)
        session.add(job)
        await session.flush()
        await recall_jobs.handle_recall_process(session, job)
        await session.commit()

        # The meeting-from-recording interaction.
        rec_interaction = (
            await session.execute(
                select(Interaction).where(Interaction.raw_table == "raw_recording")
            )
        ).scalar_one()

        speakers = (
            await session.execute(
                select(InteractionParticipant.person_id).where(
                    InteractionParticipant.interaction_id == rec_interaction.id,
                    InteractionParticipant.role == "speaker",
                )
            )
        ).scalars().all()
        # Jane (candidate-set match) + Carol (email) resolved; Mystery did not.
        assert jane.id in speakers
        assert len(speakers) == 2

        # Carol was created via the email anchor; Mystery was never auto-created.
        assert (await session.execute(select(Person).where(Person.primary_email == "carol@acme.com"))).scalar_one_or_none() is not None
        names = (await session.execute(select(Person.display_name))).scalars().all()
        assert "Mystery Person" not in names

        # The name-only match was recorded as a probabilistic decision.
        methods = (await session.execute(select(ResolutionDecision.method))).scalars().all()
        assert "probabilistic" in methods
