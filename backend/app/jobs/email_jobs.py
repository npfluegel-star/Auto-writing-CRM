"""Email vertical-slice job handlers.

``gmail.sync``    — the cursor engine: full-sync bootstrap or incremental ``history.list``
                    with a 404 -> full-sync fallback, landing raw emails idempotently and
                    enqueuing one ``email.process`` per newly-landed message.
``email.process`` — orchestrates extract -> resolve -> write for a single raw email.

Orchestration here is deterministic code; the only LLM call is inside the extract stage.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.anthropic_client import extract
from app.integrations.gmail import GmailClient, HistoryIdExpired, parse_message
from app.integrations.google_auth import get_access_token
from app.jobs import queue
from app.jobs.registry import register
from app.models.ops import Job, SyncCursor
from app.models.raw import RawEmail
from app.models.tenancy import AppUser
from app.pipeline.resolve import resolve_email_participants
from app.pipeline.write import write_interaction

logger = logging.getLogger("crm.jobs.email")

GMAIL_SOURCE = "gmail"
BOOTSTRAP_QUERY = "newer_than:90d"  # bound the initial backfill; widen later if desired
MAX_BOOTSTRAP_MESSAGES = 1000


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------- #
# Cursor helpers
# --------------------------------------------------------------------------- #
async def _get_or_create_cursor(session: AsyncSession, workspace_id: uuid.UUID) -> SyncCursor:
    cursor = (
        await session.execute(
            select(SyncCursor).where(
                SyncCursor.workspace_id == workspace_id,
                SyncCursor.source == GMAIL_SOURCE,
                SyncCursor.resource_id == "",
            )
        )
    ).scalar_one_or_none()
    if cursor is None:
        cursor = SyncCursor(workspace_id=workspace_id, source=GMAIL_SOURCE, resource_id="")
        session.add(cursor)
        await session.flush()
    return cursor


async def _land_email(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    message: dict,
) -> uuid.UUID | None:
    """Idempotently land a Gmail message into raw_email. Returns the new row id if this
    was a first insert, else None (already present)."""
    stmt = (
        pg_insert(RawEmail)
        .values(
            workspace_id=workspace_id,
            gmail_message_id=message["id"],
            gmail_thread_id=message.get("threadId"),
            history_id=str(message["historyId"]) if message.get("historyId") else None,
            payload=message,
            ingested_at=_now(),
        )
        .on_conflict_do_nothing(index_elements=["workspace_id", "gmail_message_id"])
        .returning(RawEmail.id)
    )
    new_id = (await session.execute(stmt)).scalar_one_or_none()
    return new_id


async def _fetch_land_enqueue(
    session: AsyncSession,
    client: GmailClient,
    *,
    workspace_id: uuid.UUID,
    owner_user_id: uuid.UUID,
    message_id: str,
) -> None:
    message = await client.get_message(message_id)
    raw_id = await _land_email(session, workspace_id=workspace_id, message=message)
    if raw_id is not None:
        await queue.enqueue(
            session,
            type="email.process",
            payload={"raw_email_id": str(raw_id), "owner_user_id": str(owner_user_id)},
            workspace_id=workspace_id,
        )


# --------------------------------------------------------------------------- #
# Sync paths
# --------------------------------------------------------------------------- #
async def _full_sync(
    session: AsyncSession,
    client: GmailClient,
    cursor: SyncCursor,
    *,
    workspace_id: uuid.UUID,
    owner_user_id: uuid.UUID,
) -> None:
    logger.info("gmail full sync for workspace %s", workspace_id)
    seen = 0
    page_token: str | None = None
    while seen < MAX_BOOTSTRAP_MESSAGES:
        page = await client.list_message_ids(page_token=page_token, query=BOOTSTRAP_QUERY)
        for m in page.get("messages", []):
            await _fetch_land_enqueue(
                session, client, workspace_id=workspace_id, owner_user_id=owner_user_id,
                message_id=m["id"],
            )
            seen += 1
            if seen >= MAX_BOOTSTRAP_MESSAGES:
                break
        page_token = page.get("nextPageToken")
        if not page_token:
            break

    # Anchor the cursor at the mailbox's current historyId for subsequent incrementals.
    profile = await client.get_profile()
    cursor.history_id = str(profile["historyId"])
    cursor.last_full_sync_at = _now()
    cursor.last_synced_at = _now()
    await session.flush()


async def _incremental_sync(
    session: AsyncSession,
    client: GmailClient,
    cursor: SyncCursor,
    *,
    workspace_id: uuid.UUID,
    owner_user_id: uuid.UUID,
) -> None:
    start = cursor.history_id
    assert start is not None
    logger.info("gmail incremental sync for workspace %s from historyId=%s", workspace_id, start)

    latest_history_id = start
    page_token: str | None = None
    while True:
        page = await client.list_history(start, page_token=page_token)
        latest_history_id = str(page.get("historyId", latest_history_id))
        for record in page.get("history", []):
            for added in record.get("messagesAdded", []):
                msg = added.get("message", {})
                if msg.get("id"):
                    await _fetch_land_enqueue(
                        session, client, workspace_id=workspace_id,
                        owner_user_id=owner_user_id, message_id=msg["id"],
                    )
        page_token = page.get("nextPageToken")
        if not page_token:
            break

    cursor.history_id = latest_history_id
    cursor.last_synced_at = _now()
    await session.flush()


@register("gmail.sync")
async def handle_gmail_sync(session: AsyncSession, job: Job) -> None:
    """Sync a user's Gmail. Incremental when a cursor exists, full otherwise; an expired
    cursor (404) falls back to a full sync and re-initializes."""
    user_id = uuid.UUID(job.payload["user_id"])
    user = await session.get(AppUser, user_id)
    if user is None:
        raise ValueError(f"gmail.sync: unknown user {user_id}")

    workspace_id = user.workspace_id
    access_token = await get_access_token(session, user)
    client = GmailClient(access_token)
    cursor = await _get_or_create_cursor(session, workspace_id)

    if cursor.history_id is None:
        await _full_sync(session, client, cursor, workspace_id=workspace_id, owner_user_id=user.id)
        return

    try:
        await _incremental_sync(
            session, client, cursor, workspace_id=workspace_id, owner_user_id=user.id
        )
    except HistoryIdExpired:
        logger.warning("historyId expired for workspace %s; performing full re-sync", workspace_id)
        cursor.history_id = None
        await _full_sync(session, client, cursor, workspace_id=workspace_id, owner_user_id=user.id)


@register("gmail.watch")
async def handle_gmail_watch(session: AsyncSession, job: Job) -> None:
    """(Re)register the Gmail push channel via ``users.watch`` and record its expiry.

    Run on a renewal cron well inside the ~7-day channel lifetime. The push delivery is
    only a nudge to sync — the stored cursor remains the source of truth — so a missed
    renewal degrades gracefully to the cron poll backstop rather than losing data.
    """
    from app.core.config import settings

    if not settings.gmail_pubsub_topic:
        logger.warning("gmail.watch: GMAIL_PUBSUB_TOPIC unset; skipping")
        return

    user = await session.get(AppUser, uuid.UUID(job.payload["user_id"]))
    if user is None:
        raise ValueError("gmail.watch: unknown user")

    client = GmailClient(await get_access_token(session, user))
    result = await client.watch(settings.gmail_pubsub_topic)
    cursor = await _get_or_create_cursor(session, user.workspace_id)
    # First-ever watch returns the baseline historyId; adopt it if we have no cursor yet.
    if cursor.history_id is None and result.get("historyId"):
        cursor.history_id = str(result["historyId"])
    expiration_ms = result.get("expiration")
    if expiration_ms:
        cursor.channel_expires_at = datetime.fromtimestamp(int(expiration_ms) / 1000, tz=timezone.utc)
    await session.flush()


@register("email.process")
async def handle_email_process(session: AsyncSession, job: Job) -> None:
    """Extract -> resolve -> write for a single landed email."""
    raw_id = uuid.UUID(job.payload["raw_email_id"])
    owner_user_id = (
        uuid.UUID(job.payload["owner_user_id"]) if job.payload.get("owner_user_id") else None
    )
    raw = await session.get(RawEmail, raw_id)
    if raw is None:
        raise ValueError(f"email.process: unknown raw_email {raw_id}")
    if raw.processed_at is not None:
        logger.info("email.process: raw_email %s already processed; skipping", raw_id)
        return

    parsed = parse_message(raw.payload)
    extraction = await extract(subject=parsed.subject, body=parsed.body_text or parsed.snippet or "")
    participants = await resolve_email_participants(
        session, raw_email=raw, parsed=parsed, owner_user_id=owner_user_id
    )
    await write_interaction(
        session,
        workspace_id=raw.workspace_id,
        owner_user_id=owner_user_id,
        raw_table="raw_email",
        raw_id=raw.id,
        interaction_type="email",
        occurred_at=parsed.occurred_at,
        subject=parsed.subject,
        extraction=extraction,
        participants=participants,
    )
    raw.processed_at = _now()
    from app.jobs.embedding_jobs import enqueue_embedding

    await enqueue_embedding(session, workspace_id=raw.workspace_id, raw_table="raw_email", raw_id=raw.id)
    await session.flush()
