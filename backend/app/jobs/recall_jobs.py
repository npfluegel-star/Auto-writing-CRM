"""Recall.ai meeting job handlers.

``recall.ingest``      — fetch the recording + transcript, land raw_recording
                         idempotently, and (once transcription is confirmed done) enqueue
                         processing and the gated audio purge.
``recall.process``     — parse the transcript, resolve speakers against the meeting's
                         calendar-attendee candidate set, and write the meeting interaction.
``recall.purge_audio`` — Granola posture: delete the audio at Recall ONLY after the
                         transcript is confirmed stored; stamp audio_deleted_at.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.integrations.anthropic_client import extract
from app.integrations.recall import (
    EVENT_TRANSCRIPT_DONE,
    EVENT_TRANSCRIPT_FAILED,
    RecallClient,
    parse_transcript,
)
from app.jobs import queue
from app.jobs.registry import register
from app.models.ops import Job
from app.models.raw import RawRecording
from app.models.tenancy import AppUser
from app.pipeline.resolve import find_meeting_candidate_set, resolve_transcript_speakers
from app.pipeline.write import write_interaction

logger = logging.getLogger("crm.jobs.recall")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


async def _resolve_user(session: AsyncSession, payload: dict) -> AppUser | None:
    """Map a recording to its owning user — from metadata, else the sole connected user."""
    if payload.get("user_id"):
        return await session.get(AppUser, uuid.UUID(payload["user_id"]))
    stmt = select(AppUser)
    if payload.get("workspace_id"):
        stmt = stmt.where(AppUser.workspace_id == uuid.UUID(payload["workspace_id"]))
    else:
        stmt = stmt.where(AppUser.google_tokens.isnot(None))
    return (await session.execute(stmt.limit(1))).scalar_one_or_none()


def _status_from_event(event: str | None) -> str:
    if event == EVENT_TRANSCRIPT_DONE:
        return "done"
    if event == EVENT_TRANSCRIPT_FAILED:
        return "failed"
    return "processing"


@register("recall.ingest")
async def handle_recall_ingest(session: AsyncSession, job: Job) -> None:
    payload = job.payload
    recording_id = payload["recording_id"]
    user = await _resolve_user(session, payload)
    if user is None:
        raise ValueError("recall.ingest: could not resolve owning user")
    workspace_id = user.workspace_id

    status = _status_from_event(payload.get("event"))
    transcript_json = payload.get("transcript")  # tests may inject directly
    participants = payload.get("participants")
    meta: dict = {"started_at": payload.get("started_at"), "title": payload.get("title")}

    # Fetch from Recall when configured and not pre-supplied.
    if settings.recall_api_key and transcript_json is None:
        client = RecallClient(settings.recall_api_key, settings.recall_api_base)
        recording = await client.get_recording(recording_id)
        participants = participants or recording.get("participants")
        meta["started_at"] = meta["started_at"] or recording.get("started_at")
        meta["title"] = meta["title"] or recording.get("meeting_metadata", {}).get("title")
        transcript_ref = payload.get("transcript_id") or (recording.get("transcript") or {}).get("id")
        if status == "done" and transcript_ref:
            tdoc = await client.get_transcript(transcript_ref)
            download_url = (tdoc.get("data") or {}).get("download_url") or tdoc.get("download_url")
            transcript_json = await client.download_json(download_url) if download_url else tdoc

    stmt = (
        pg_insert(RawRecording)
        .values(
            workspace_id=workspace_id,
            recall_recording_id=recording_id,
            transcript_status=status,
            transcript=transcript_json,
            participants=participants,
            meta=meta,
            ingested_at=_now(),
        )
        .on_conflict_do_update(
            index_elements=["workspace_id", "recall_recording_id"],
            set_={
                "transcript_status": status,
                "transcript": transcript_json,
                "participants": participants,
                "meta": meta,
            },
        )
        .returning(RawRecording.id)
    )
    raw_id = (await session.execute(stmt)).scalar_one()

    # Only proceed to processing/purge once the transcript is confirmed stored.
    if status == "done" and transcript_json is not None:
        await queue.enqueue(
            session, type="recall.process",
            payload={"raw_recording_id": str(raw_id), "owner_user_id": str(user.id)},
            workspace_id=workspace_id,
        )
        await queue.enqueue(
            session, type="recall.purge_audio",
            payload={"raw_recording_id": str(raw_id)}, workspace_id=workspace_id,
        )
    await session.flush()


@register("recall.process")
async def handle_recall_process(session: AsyncSession, job: Job) -> None:
    raw_id = uuid.UUID(job.payload["raw_recording_id"])
    owner_user_id = (
        uuid.UUID(job.payload["owner_user_id"]) if job.payload.get("owner_user_id") else None
    )
    raw = await session.get(RawRecording, raw_id)
    if raw is None:
        raise ValueError(f"recall.process: unknown raw_recording {raw_id}")
    if raw.processed_at is not None:
        return

    parsed = parse_transcript(raw.transcript, raw.participants)
    started_at = _parse_iso((raw.meta or {}).get("started_at"))
    candidate_set = await find_meeting_candidate_set(
        session, workspace_id=raw.workspace_id, around=started_at
    )
    participants = await resolve_transcript_speakers(
        session, raw_recording=raw, parsed=parsed, candidate_set=candidate_set,
        owner_user_id=owner_user_id,
    )
    title = (raw.meta or {}).get("title") or "Meeting"
    extraction = await extract(subject=title, body=parsed.text)
    await write_interaction(
        session,
        workspace_id=raw.workspace_id,
        owner_user_id=owner_user_id,
        raw_table="raw_recording",
        raw_id=raw.id,
        interaction_type="meeting",
        occurred_at=started_at,
        subject=title,
        extraction=extraction,
        participants=participants,
    )
    raw.processed_at = _now()
    from app.jobs.embedding_jobs import enqueue_embedding

    await enqueue_embedding(session, workspace_id=raw.workspace_id, raw_table="raw_recording", raw_id=raw.id)
    await session.flush()


@register("recall.purge_audio")
async def handle_recall_purge_audio(session: AsyncSession, job: Job) -> None:
    """Delete the audio at Recall — but only after the transcript is confirmed stored.

    This gate is the safety property: never delete audio that hasn't been transcribed.
    """
    raw_id = uuid.UUID(job.payload["raw_recording_id"])
    raw = await session.get(RawRecording, raw_id)
    if raw is None:
        raise ValueError(f"recall.purge_audio: unknown raw_recording {raw_id}")
    if raw.audio_deleted_at is not None:
        return  # already purged

    if raw.transcript_status != "done" or raw.transcript is None:
        logger.warning(
            "recall.purge_audio: refusing to delete %s — transcript not confirmed (status=%s)",
            raw.recall_recording_id, raw.transcript_status,
        )
        return

    if not settings.recall_api_key:
        logger.warning("recall.purge_audio: RECALL_API_KEY unset; cannot purge audio yet")
        return

    client = RecallClient(settings.recall_api_key, settings.recall_api_base)
    await client.delete_recording(raw.recall_recording_id)
    raw.audio_deleted_at = _now()
    await session.flush()
