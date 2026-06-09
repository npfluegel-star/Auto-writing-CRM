"""Raw landing layer: immutable, append-only record of everything ingested.

Deduplicated on the source system's IDs. Nothing edits these rows (calendar events
are the documented exception — they mutate, so they upsert). When an extraction
prompt improves, raw is what gets re-processed. Every core interaction points back
to a raw row here, which is the audit trail.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.base import TimestampMixin, WorkspaceMixin, uuid_pk


class RawEmail(Base, TimestampMixin, WorkspaceMixin):
    __tablename__ = "raw_email"
    __table_args__ = (
        UniqueConstraint("workspace_id", "gmail_message_id", name="uq_raw_email_msg"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    gmail_message_id: Mapped[str] = mapped_column(String(255), nullable=False)
    gmail_thread_id: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    history_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Verbatim payload as returned by the Gmail API (headers + body + metadata).
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)

    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    # NULL until an extraction job has processed this row.
    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )


class RawCalendarEvent(Base, TimestampMixin, WorkspaceMixin):
    """Calendar events mutate, so this table is upserted (version bumps on change)."""

    __tablename__ = "raw_calendar_event"
    __table_args__ = (
        UniqueConstraint("workspace_id", "gcal_event_id", name="uq_raw_cal_event"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    gcal_event_id: Mapped[str] = mapped_column(String(255), nullable=False)
    calendar_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)

    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )


class RawRecording(Base, TimestampMixin, WorkspaceMixin):
    """A meeting recording from Recall.ai.

    Stores the transcript + participant list. Audio is purged after transcription is
    confirmed complete (Granola posture); ``audio_deleted_at`` records that purge.
    """

    __tablename__ = "raw_recording"
    __table_args__ = (
        UniqueConstraint("workspace_id", "recall_recording_id", name="uq_raw_recording"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    recall_recording_id: Mapped[str] = mapped_column(String(255), nullable=False)

    # Recall transcript status (e.g. processing | done | failed). We only delete audio
    # once this reaches a confirmed-complete state.
    transcript_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    transcript: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    participants: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    meta: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    audio_deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
