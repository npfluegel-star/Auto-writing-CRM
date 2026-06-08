"""Ops layer: the plumbing — a Postgres-backed job queue and incremental-sync cursors.

The queue needs no extra infrastructure: workers claim rows with row-level locking that
skips locked rows (``FOR UPDATE SKIP LOCKED``). Orchestration is deterministic code; the
LLM is only ever called inside a job handler, never to move data or trigger work.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    DateTime,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.base import TimestampMixin, uuid_pk

JOB_STATUSES = ("queued", "running", "done", "failed")


class Job(Base, TimestampMixin):
    __tablename__ = "job"

    id: Mapped[uuid.UUID] = uuid_pk()
    # Nullable so infra/no-op jobs can exist without a workspace.
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True, index=True)

    type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)

    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued", index=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Earliest time the job may be claimed (used for retry backoff / scheduling).
    run_after: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), index=True
    )
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class SyncCursor(Base, TimestampMixin):
    """Incremental-sync cursor per (workspace, source).

    Gmail uses a ``history_id``; Calendar uses a ``sync_token``. Both expire and need
    re-initialization (full sync), which is why ``last_full_sync_at`` is tracked.
    """

    __tablename__ = "sync_cursor"
    __table_args__ = (
        UniqueConstraint("workspace_id", "source", "resource_id", name="uq_sync_cursor"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    workspace_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    # e.g. "gmail" | "calendar". resource_id disambiguates multiple calendars.
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    resource_id: Mapped[str] = mapped_column(String(255), nullable=False, default="")

    history_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sync_token: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Push-channel bookkeeping (Phase 2/3): channel id + expiry for renewal cron.
    # channel_resource_id is the Calendar push channel's resourceId, needed (with
    # channel_id) to stop a channel before re-registering.
    channel_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    channel_resource_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    channel_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    last_full_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
