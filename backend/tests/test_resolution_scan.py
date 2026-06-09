"""Duplicate-scan mechanics (DB-backed): auto-merge, queue, and rejection suppression."""

from __future__ import annotations

from sqlalchemy import func, select

from app.jobs import resolution_jobs
from app.models.core import MergeCandidate, MergeEvent, Organization, Person
from app.models.ops import Job
from app.models.tenancy import Workspace
from tests.conftest import requires_db

pytestmark = requires_db

# Distinct filler names (not trigram-similar to the dup) to give TF a realistic total.
FILLERS = ["Xavier Quinn", "Omar Patel", "Lena Vogt", "Priya Nair", "Tom Becker"]


async def _seed_dups(session):
    ws = Workspace(name="T")
    session.add(ws)
    await session.flush()
    org = Organization(workspace_id=ws.id, name="Acme", primary_domain="acme.com")
    session.add(org)
    await session.flush()
    # A strong duplicate pair: exact name, same domain, same org, similar local-part.
    a = Person(workspace_id=ws.id, display_name="Jane Doe", primary_email="jane@acme.com", organization_id=org.id)
    b = Person(workspace_id=ws.id, display_name="Jane Doe", primary_email="jane.doe@acme.com", organization_id=org.id)
    session.add_all([a, b])
    for n in FILLERS:
        session.add(Person(workspace_id=ws.id, display_name=n))
    await session.flush()
    return ws, a, b


def _scan_job(ws_id, auto_merge):
    return Job(type="resolution.scan", payload={"workspace_id": str(ws_id), "auto_merge": auto_merge}, workspace_id=ws_id)


async def test_scan_auto_merges_strong_duplicate(session_factory):
    async with session_factory() as session:
        ws, a, b = await _seed_dups(session)
        job = _scan_job(ws.id, True)
        session.add(job)
        await session.flush()

        await resolution_jobs.handle_resolution_scan(session, job)
        await session.commit()

        # Exactly one of the pair is now merged away, and a merge event was recorded.
        merged = (
            await session.execute(select(Person).where(Person.merged_into_id.isnot(None)))
        ).scalars().all()
        assert len(merged) == 1
        assert (await session.execute(select(func.count()).select_from(MergeEvent))).scalar_one() == 1
        cand = (await session.execute(select(MergeCandidate))).scalar_one()
        assert cand.status == "confirmed" and cand.merge_event_id is not None


async def test_scan_without_auto_merge_queues_candidate(session_factory):
    async with session_factory() as session:
        ws, a, b = await _seed_dups(session)
        job = _scan_job(ws.id, False)
        session.add(job)
        await session.flush()

        await resolution_jobs.handle_resolution_scan(session, job)
        await session.commit()

        # No merge; a pending candidate awaits review.
        assert (await session.execute(select(func.count()).select_from(MergeEvent))).scalar_one() == 0
        assert (await session.execute(select(func.count()).select_from(Person).where(Person.merged_into_id.isnot(None)))).scalar_one() == 0
        cand = (await session.execute(select(MergeCandidate))).scalar_one()
        assert cand.status == "pending"


async def test_scan_does_not_resurrect_rejected_candidate(session_factory):
    async with session_factory() as session:
        ws, a, b = await _seed_dups(session)
        low, high = (a.id, b.id) if str(a.id) < str(b.id) else (b.id, a.id)
        session.add(
            MergeCandidate(workspace_id=ws.id, person_low_id=low, person_high_id=high,
                           score=0.99, status="rejected")
        )
        await session.flush()
        job = _scan_job(ws.id, False)
        session.add(job)
        await session.flush()

        await resolution_jobs.handle_resolution_scan(session, job)
        await session.commit()

        # Still exactly one candidate row and still rejected (not re-suggested).
        cands = (await session.execute(select(MergeCandidate))).scalars().all()
        assert len(cands) == 1 and cands[0].status == "rejected"
