"""Inbound webhooks.

Gmail push (via Google Cloud Pub/Sub): a delivery is just a *nudge* — we verify the
shared-secret token, identify the mailbox, and enqueue a ``gmail.sync`` that reads from
the stored cursor (the cursor, not the push payload, is the source of truth). Dropped or
duplicate deliveries therefore cannot lose or double-write data; the cron poll backstop
covers anything push misses.
"""

from __future__ import annotations

import base64
import json
import logging

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import get_session
from app.jobs import queue
from app.models.ops import SyncCursor
from app.models.tenancy import AppUser

logger = logging.getLogger("crm.webhooks")
router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])


@router.post("/google/gmail")
async def gmail_push(
    request: Request,
    token: str | None = None,
    session: AsyncSession = Depends(get_session),
) -> Response:
    # Verify the shared secret echoed in the subscription's push URL.
    expected = settings.google_pubsub_verification_token
    if expected and token != expected:
        return Response(status_code=403)

    envelope = await request.json()
    message = (envelope or {}).get("message", {})
    data_b64 = message.get("data")
    if not data_b64:
        return Response(status_code=204)  # malformed/empty — ack so Pub/Sub stops retrying

    try:
        payload = json.loads(base64.b64decode(data_b64).decode("utf-8"))
    except (ValueError, json.JSONDecodeError):
        logger.warning("gmail push: undecodable data")
        return Response(status_code=204)

    email_address = payload.get("emailAddress")
    user = (
        await session.execute(select(AppUser).where(AppUser.email == email_address))
    ).scalar_one_or_none()
    if user is None:
        logger.warning("gmail push: no user for %s", email_address)
        return Response(status_code=204)

    await queue.enqueue(
        session, type="gmail.sync", payload={"user_id": str(user.id)}, workspace_id=user.workspace_id
    )
    await session.commit()
    return Response(status_code=204)


@router.post("/google/calendar")
async def calendar_push(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> Response:
    """Calendar push: identify the channel, then enqueue a syncToken-based sync.

    Like Gmail, the delivery is only a nudge — the stored syncToken is the source of
    truth — so dropped/duplicate deliveries can't lose or double-write data.
    """
    headers = request.headers
    expected = settings.google_calendar_channel_token
    if expected and headers.get("x-goog-channel-token") != expected:
        return Response(status_code=403)

    # The initial handshake message carries state "sync"; nothing to do.
    if headers.get("x-goog-resource-state") == "sync":
        return Response(status_code=204)

    channel_id = headers.get("x-goog-channel-id")
    cursor = (
        await session.execute(select(SyncCursor).where(SyncCursor.channel_id == channel_id))
    ).scalar_one_or_none()
    if cursor is None:
        logger.warning("calendar push: no cursor for channel %s", channel_id)
        return Response(status_code=204)

    user = (
        await session.execute(
            select(AppUser)
            .where(AppUser.workspace_id == cursor.workspace_id, AppUser.google_tokens.isnot(None))
            .limit(1)
        )
    ).scalar_one_or_none()
    if user is None:
        return Response(status_code=204)

    await queue.enqueue(
        session,
        type="calendar.sync",
        payload={"user_id": str(user.id), "calendar_id": cursor.resource_id or "primary"},
        workspace_id=user.workspace_id,
    )
    await session.commit()
    return Response(status_code=204)
