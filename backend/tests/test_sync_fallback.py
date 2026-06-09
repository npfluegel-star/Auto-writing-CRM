"""Cursor-recovery test: an expired historyId (404) falls back to a full re-sync.

Uses a fake Gmail client so no network/credentials are needed. This guards the most
likely source of silent data corruption (see plan risks).
"""

from __future__ import annotations

from sqlalchemy import func, select

from app.integrations.gmail import HistoryIdExpired
from app.jobs import email_jobs
from app.models.ops import Job, SyncCursor
from app.models.raw import RawEmail
from app.models.tenancy import AppUser, Workspace
from tests.conftest import requires_db

pytestmark = requires_db


class FakeGmailClient:
    """Incremental sync 404s (stale cursor); full sync returns one message."""

    def __init__(self, *_a, **_k):
        pass

    async def list_history(self, *_a, **_k):
        raise HistoryIdExpired("stale")

    async def list_message_ids(self, page_token=None, query=None):
        if page_token:
            return {"messages": []}
        return {"messages": [{"id": "m1"}], "nextPageToken": None}

    async def get_message(self, message_id):
        return {
            "id": message_id,
            "threadId": "t1",
            "historyId": "2002",
            "internalDate": "1700000000000",
            "payload": {"headers": [{"name": "From", "value": "a@acme.com"}]},
        }

    async def get_profile(self):
        return {"emailAddress": "me@acme.com", "historyId": "5005"}


async def test_expired_history_id_triggers_full_resync(session_factory, monkeypatch):
    monkeypatch.setattr(email_jobs, "GmailClient", FakeGmailClient)

    async def _fake_token(_session, _user):
        return "fake-access-token"

    monkeypatch.setattr(email_jobs, "get_access_token", _fake_token)

    async with session_factory() as session:
        ws = Workspace(name="Test")
        session.add(ws)
        await session.flush()
        user = AppUser(
            workspace_id=ws.id, email="me@acme.com", google_tokens={"access_token": "x"}
        )
        session.add(user)
        # Stale cursor: incremental will be attempted, then 404 -> full re-sync.
        session.add(SyncCursor(workspace_id=ws.id, source="gmail", resource_id="", history_id="111"))
        await session.flush()

        job = Job(type="gmail.sync", payload={"user_id": str(user.id)}, workspace_id=ws.id)
        session.add(job)
        await session.flush()

        await email_jobs.handle_gmail_sync(session, job)
        await session.commit()

        # The message landed and the cursor was re-anchored at the profile historyId.
        assert (await session.execute(select(func.count()).select_from(RawEmail))).scalar_one() == 1
        cursor = (await session.execute(select(SyncCursor))).scalar_one()
        assert cursor.history_id == "5005"
        assert cursor.last_full_sync_at is not None

        # A follow-up email.process was enqueued for the landed message.
        process_jobs = (
            await session.execute(select(Job).where(Job.type == "email.process"))
        ).scalars().all()
        assert len(process_jobs) == 1
