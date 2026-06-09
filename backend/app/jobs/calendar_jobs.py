"""Calendar vertical-slice job handlers.

``calendar.sync``    — the cursor engine: full-sync bootstrap or incremental
                       ``events.list`` with a 410 -> full-sync fallback, upserting raw
                       events idempotently and enqueuing ``calendar.process`` per change.
``calendar.watch``   — (re)register the Calendar push channel and record id/expiry.
``calendar.process`` — extract -> resolve (organizer + attendees) -> write the meeting
                       interaction. Attendees become the Phase 4 speaker candidate set.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.integrations.anthropic_client import extract
from app.integrations.calendar import CalendarClient, SyncTokenExpired, parse_event
from app.integrations.google_auth import get_access_token
from app.jobs import queue
from app.jobs.registry import register
from app.models.ops import Job, SyncCursor
from app.models.raw import RawCalendarEvent
from app.models.tenancy import AppUser
from app.pipeline.resolve import resolve_calendar_participants
from app.pipeline.write import write_interaction

logger = logging.getLogger("crm.jobs.calendar")

CALENDAR_SOURCE = "calendar"
DEFAULT_CALENDAR_ID = "primary"
BOOTSTRAP_LOOKBACK = timedelta(days=90)


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _get_or_create_cursor(
    session: AsyncSession, workspace_id: uuid.UUID, calendar_id: str
) -> SyncCursor:
    cursor = (
        await session.execute(
            select(SyncCursor).where(
                SyncCursor.workspace_id == workspace_id,
                SyncCursor.source == CALENDAR_SOURCE,
                SyncCursor.resource_id == calendar_id,
            )
        )
    ).scalar_one_or_none()
    if cursor is None:
        cursor = SyncCursor(workspace_id=workspace_id, source=CALENDAR_SOURCE, resource_id=calendar_id)
        session.add(cursor)
        await session.flush()
    return cursor


async def _land_event(
    session: AsyncSession, *, workspace_id: uuid.UUID, calendar_id: str, event: dict
) -> uuid.UUID:
    """Upsert a calendar event (events mutate). Bumps version and resets processed_at on
    change, then returns the row id so the caller can enqueue (re)processing."""
    now = _now()
    stmt = (
        pg_insert(RawCalendarEvent)
        .values(
            workspace_id=workspace_id,
            gcal_event_id=event["id"],
            calendar_id=calendar_id,
            version=1,
            payload=event,
            ingested_at=now,
        )
        .on_conflict_do_update(
            index_elements=["workspace_id", "gcal_event_id"],
            set_={
                "payload": event,
                "version": RawCalendarEvent.version + 1,
                "ingested_at": now,
                "processed_at": None,
            },
        )
        .returning(RawCalendarEvent.id)
    )
    return (await session.execute(stmt)).scalar_one()


async def _process_page_items(
    session: AsyncSession, items: list[dict], *, workspace_id: uuid.UUID, calendar_id: str, owner_user_id: uuid.UUID
) -> None:
    for event in items:
        raw_id = await _land_event(session, workspace_id=workspace_id, calendar_id=calendar_id, event=event)
        # Cancelled events are recorded in raw (audit) but produce no interaction.
        if event.get("status") == "cancelled":
            raw = await session.get(RawCalendarEvent, raw_id)
            if raw:
                raw.processed_at = _now()
            continue
        await queue.enqueue(
            session,
            type="calendar.process",
            payload={"raw_event_id": str(raw_id), "owner_user_id": str(owner_user_id)},
            workspace_id=workspace_id,
        )


async def _full_sync(
    session: AsyncSession, client: CalendarClient, cursor: SyncCursor,
    *, workspace_id: uuid.UUID, calendar_id: str, owner_user_id: uuid.UUID,
) -> None:
    logger.info("calendar full sync for workspace %s calendar %s", workspace_id, calendar_id)
    time_min = _now() - BOOTSTRAP_LOOKBACK
    page_token: str | None = None
    next_sync_token: str | None = None
    while True:
        page = await client.list_events(
            calendar_id=calendar_id, page_token=page_token, time_min=time_min
        )
        await _process_page_items(
            session, page.get("items", []), workspace_id=workspace_id,
            calendar_id=calendar_id, owner_user_id=owner_user_id,
        )
        next_sync_token = page.get("nextSyncToken", next_sync_token)
        page_token = page.get("nextPageToken")
        if not page_token:
            break

    cursor.sync_token = next_sync_token
    cursor.last_full_sync_at = _now()
    cursor.last_synced_at = _now()
    await session.flush()


async def _incremental_sync(
    session: AsyncSession, client: CalendarClient, cursor: SyncCursor,
    *, workspace_id: uuid.UUID, calendar_id: str, owner_user_id: uuid.UUID,
) -> None:
    logger.info("calendar incremental sync for workspace %s calendar %s", workspace_id, calendar_id)
    page_token: str | None = None
    next_sync_token = cursor.sync_token
    while True:
        page = await client.list_events(
            calendar_id=calendar_id, sync_token=cursor.sync_token, page_token=page_token
        )
        await _process_page_items(
            session, page.get("items", []), workspace_id=workspace_id,
            calendar_id=calendar_id, owner_user_id=owner_user_id,
        )
        next_sync_token = page.get("nextSyncToken", next_sync_token)
        page_token = page.get("nextPageToken")
        if not page_token:
            break

    cursor.sync_token = next_sync_token
    cursor.last_synced_at = _now()
    await session.flush()


@register("calendar.sync")
async def handle_calendar_sync(session: AsyncSession, job: Job) -> None:
    user = await session.get(AppUser, uuid.UUID(job.payload["user_id"]))
    if user is None:
        raise ValueError("calendar.sync: unknown user")
    calendar_id = job.payload.get("calendar_id", DEFAULT_CALENDAR_ID)

    client = CalendarClient(await get_access_token(session, user))
    cursor = await _get_or_create_cursor(session, user.workspace_id, calendar_id)
    kw = dict(workspace_id=user.workspace_id, calendar_id=calendar_id, owner_user_id=user.id)

    if cursor.sync_token is None:
        await _full_sync(session, client, cursor, **kw)
        return
    try:
        await _incremental_sync(session, client, cursor, **kw)
    except SyncTokenExpired:
        logger.warning("syncToken expired for workspace %s; full re-sync", user.workspace_id)
        cursor.sync_token = None
        await _full_sync(session, client, cursor, **kw)


@register("calendar.watch")
async def handle_calendar_watch(session: AsyncSession, job: Job) -> None:
    """(Re)register the Calendar push channel. Stops the prior channel first to avoid
    accumulating zombies. A missed renewal degrades to the cron poll backstop."""
    if not settings.public_base_url:
        logger.warning("calendar.watch: PUBLIC_BASE_URL unset; skipping")
        return
    user = await session.get(AppUser, uuid.UUID(job.payload["user_id"]))
    if user is None:
        raise ValueError("calendar.watch: unknown user")
    calendar_id = job.payload.get("calendar_id", DEFAULT_CALENDAR_ID)

    client = CalendarClient(await get_access_token(session, user))
    cursor = await _get_or_create_cursor(session, user.workspace_id, calendar_id)

    if cursor.channel_id and cursor.channel_resource_id:
        try:
            await client.stop_channel(
                channel_id=cursor.channel_id, resource_id=cursor.channel_resource_id
            )
        except Exception:  # noqa: BLE001 - stopping is best-effort cleanup
            logger.warning("calendar.watch: failed to stop old channel; continuing")

    address = f"{settings.public_base_url.rstrip('/')}/api/webhooks/google/calendar"
    result = await client.watch(
        calendar_id=calendar_id, address=address,
        token=settings.google_calendar_channel_token, ttl_seconds=7 * 24 * 3600,
    )
    cursor.channel_id = result.get("id")
    cursor.channel_resource_id = result.get("resourceId")
    expiration_ms = result.get("expiration")
    if expiration_ms:
        cursor.channel_expires_at = datetime.fromtimestamp(int(expiration_ms) / 1000, tz=timezone.utc)
    await session.flush()


@register("calendar.process")
async def handle_calendar_process(session: AsyncSession, job: Job) -> None:
    raw_id = uuid.UUID(job.payload["raw_event_id"])
    owner_user_id = (
        uuid.UUID(job.payload["owner_user_id"]) if job.payload.get("owner_user_id") else None
    )
    raw = await session.get(RawCalendarEvent, raw_id)
    if raw is None:
        raise ValueError(f"calendar.process: unknown raw_calendar_event {raw_id}")
    if raw.processed_at is not None:
        return

    parsed = parse_event(raw.payload)
    if parsed.is_cancelled:
        raw.processed_at = _now()
        await session.flush()
        return

    extraction = await extract(subject=parsed.summary, body=parsed.description or "")
    participants = await resolve_calendar_participants(
        session, raw_event=raw, parsed=parsed, owner_user_id=owner_user_id
    )
    await write_interaction(
        session,
        workspace_id=raw.workspace_id,
        owner_user_id=owner_user_id,
        raw_table="raw_calendar_event",
        raw_id=raw.id,
        interaction_type="meeting",
        occurred_at=parsed.occurred_at,
        subject=parsed.summary,
        extraction=extraction,
        participants=participants,
    )
    raw.processed_at = _now()
    from app.jobs.embedding_jobs import enqueue_embedding

    await enqueue_embedding(session, workspace_id=raw.workspace_id, raw_table="raw_calendar_event", raw_id=raw.id)
    await session.flush()
