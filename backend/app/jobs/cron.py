"""Scheduled cron entrypoints (run from Railway cron).

These only *enqueue* jobs; the worker does the actual work. Two commands:

  poll            — enqueue a gmail.sync for every user (the push backstop).
  renew-channels  — enqueue a gmail.watch for users whose push channel is near expiry.

Usage: ``python -m app.jobs.cron poll`` / ``python -m app.jobs.cron renew-channels``.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.core.db import SessionLocal
from app.jobs import queue
from app.models.ops import SyncCursor
from app.models.tenancy import AppUser

RENEW_WITHIN = timedelta(days=2)  # renew well inside the ~7-day channel lifetime


async def poll() -> int:
    async with SessionLocal() as session:
        users = (
            await session.execute(select(AppUser).where(AppUser.google_tokens.isnot(None)))
        ).scalars().all()
        for user in users:
            await queue.enqueue(
                session, type="gmail.sync", payload={"user_id": str(user.id)},
                workspace_id=user.workspace_id,
            )
        await session.commit()
        return len(users)


async def renew_channels() -> int:
    cutoff = datetime.now(timezone.utc) + RENEW_WITHIN
    async with SessionLocal() as session:
        cursors = (
            await session.execute(
                select(SyncCursor).where(
                    SyncCursor.source == "gmail",
                    (SyncCursor.channel_expires_at.is_(None))
                    | (SyncCursor.channel_expires_at <= cutoff),
                )
            )
        ).scalars().all()
        count = 0
        for cursor in cursors:
            user = (
                await session.execute(
                    select(AppUser).where(
                        AppUser.workspace_id == cursor.workspace_id,
                        AppUser.google_tokens.isnot(None),
                    ).limit(1)
                )
            ).scalar_one_or_none()
            if user:
                await queue.enqueue(
                    session, type="gmail.watch", payload={"user_id": str(user.id)},
                    workspace_id=user.workspace_id,
                )
                count += 1
        await session.commit()
        return count


def main() -> None:
    command = sys.argv[1] if len(sys.argv) > 1 else "poll"
    if command == "poll":
        n = asyncio.run(poll())
        print(f"enqueued gmail.sync for {n} user(s)")
    elif command == "renew-channels":
        n = asyncio.run(renew_channels())
        print(f"enqueued gmail.watch for {n} channel(s)")
    else:
        print(f"unknown command: {command}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
