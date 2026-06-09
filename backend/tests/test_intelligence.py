"""Phase 6 surfacing tests (DB-backed): embed + vector search, nudges, action items."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone

from sqlalchemy import asc, func, select

from app.integrations.embeddings import embed_query
from app.jobs import embedding_jobs
from app.models.core import ActionItem, DocumentEmbedding, Person
from app.models.ops import Job
from app.models.raw import RawEmail
from app.models.tenancy import AppUser, Workspace
from tests.conftest import requires_db

pytestmark = requires_db


def _b64(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode()).decode()


def _email(msg_id: str, subject: str, body: str) -> dict:
    return {
        "id": msg_id,
        "threadId": "t",
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [{"name": "Subject", "value": subject}, {"name": "From", "value": "a@x.com"}],
            "parts": [{"mimeType": "text/plain", "body": {"data": _b64(body)}}],
        },
    }


async def _seed(session):
    ws = Workspace(name="T")
    session.add(ws)
    await session.flush()
    return ws


async def _embed_email(session, ws, msg_id, subject, body) -> RawEmail:
    raw = RawEmail(
        workspace_id=ws.id, gmail_message_id=msg_id, payload=_email(msg_id, subject, body),
        ingested_at=datetime.now(timezone.utc),
    )
    session.add(raw)
    await session.flush()
    job = Job(type="embed.raw", payload={"raw_table": "raw_email", "raw_id": str(raw.id)}, workspace_id=ws.id)
    session.add(job)
    await session.flush()
    await embedding_jobs.handle_embed_raw(session, job)
    return raw


async def test_embed_and_cosine_search_orders_by_similarity(session_factory):
    async with session_factory() as session:
        ws = await _seed(session)
        r1 = await _embed_email(session, ws, "m1", "Fundraising", "alpha beta gamma delta")
        await _embed_email(session, ws, "m2", "Logistics", "completely unrelated content here")
        await session.commit()

        # Query with the exact stored content of doc 1 -> it must rank first (distance ~0).
        doc1 = (
            await session.execute(
                select(DocumentEmbedding).where(DocumentEmbedding.raw_id == r1.id)
            )
        ).scalar_one()
        qvec = await embed_query(doc1.content)
        distance = DocumentEmbedding.embedding.cosine_distance(qvec)
        rows = (
            await session.execute(
                select(DocumentEmbedding, distance.label("d"))
                .where(DocumentEmbedding.workspace_id == ws.id)
                .order_by(asc("d"))
            )
        ).all()
        assert rows[0][0].raw_id == r1.id
        assert float(rows[0][1]) < 1e-6  # exact match -> ~zero cosine distance


async def test_embed_is_idempotent(session_factory):
    async with session_factory() as session:
        ws = await _seed(session)
        raw = await _embed_email(session, ws, "m1", "Subj", "some body text")
        count1 = (await session.execute(select(func.count()).select_from(DocumentEmbedding))).scalar_one()
        # Re-run the same embed job; upsert keeps the row count stable.
        job = Job(type="embed.raw", payload={"raw_table": "raw_email", "raw_id": str(raw.id)}, workspace_id=ws.id)
        session.add(job)
        await session.flush()
        await embedding_jobs.handle_embed_raw(session, job)
        await session.commit()
        count2 = (await session.execute(select(func.count()).select_from(DocumentEmbedding))).scalar_one()
        assert count1 == count2 and count1 >= 1


async def test_nudges_filter(session_factory):
    async with session_factory() as session:
        ws = await _seed(session)
        now = datetime.now(timezone.utc)
        stale = Person(workspace_id=ws.id, display_name="Stale", last_interaction_at=now - timedelta(days=60))
        recent = Person(workspace_id=ws.id, display_name="Recent", last_interaction_at=now - timedelta(days=5))
        merged_stale = Person(workspace_id=ws.id, display_name="Merged", last_interaction_at=now - timedelta(days=90))
        session.add_all([stale, recent, merged_stale])
        await session.flush()
        merged_stale.merged_into_id = stale.id
        await session.flush()

        cutoff = now - timedelta(days=30)
        rows = (
            await session.execute(
                select(Person).where(
                    Person.workspace_id == ws.id,
                    Person.merged_into_id.is_(None),
                    Person.last_interaction_at.isnot(None),
                    Person.last_interaction_at < cutoff,
                )
            )
        ).scalars().all()
        names = {p.display_name for p in rows}
        assert names == {"Stale"}  # recent excluded, merged excluded


async def test_action_item_status_update(session_factory):
    async with session_factory() as session:
        ws = await _seed(session)
        ai = ActionItem(workspace_id=ws.id, description="email back", status="open")
        session.add(ai)
        await session.flush()
        ai.status = "done"
        await session.commit()
        refreshed = await session.get(ActionItem, ai.id)
        assert refreshed.status == "done"
