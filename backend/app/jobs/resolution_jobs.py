"""Resolution-hardening jobs.

``resolution.scan``     — block + score every person against trigram-similar candidates;
                          auto-merge the high-confidence band (reversibly) and queue the
                          mid band as pending merge candidates for human review.
``enrich.organization`` / ``enrich.person`` — Harmonic enrichment into the JSONB column.
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations import harmonic
from app.jobs.registry import register
from app.models.core import MergeCandidate, Organization, Person
from app.models.ops import Job
from app.resolution.blocking import block_candidates, candidate_from_person, name_frequency_u
from app.resolution.decide import classify
from app.resolution.merge import choose_survivor, merge_persons
from app.resolution.normalize import extract_domain, is_free_mail
from app.resolution.scoring import score_pair

logger = logging.getLogger("crm.jobs.resolution")


def _ordered(a: uuid.UUID, b: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID]:
    return (a, b) if str(a) < str(b) else (b, a)


@register("resolution.scan")
async def handle_resolution_scan(session: AsyncSession, job: Job) -> None:
    workspace_id = uuid.UUID(job.payload["workspace_id"])
    auto_merge = job.payload.get("auto_merge", True)

    people = (
        await session.execute(
            select(Person).where(
                Person.workspace_id == workspace_id, Person.merged_into_id.is_(None)
            )
        )
    ).scalars().all()

    consumed: set[uuid.UUID] = set()  # persons merged away during this scan
    scored: set[tuple[uuid.UUID, uuid.UUID]] = set()

    for person in people:
        if person.id in consumed:
            continue
        candidates = await block_candidates(
            session, workspace_id=workspace_id, name=person.display_name, exclude_id=person.id
        )
        name_u = await name_frequency_u(session, workspace_id=workspace_id, name=person.display_name)
        for cand in candidates:
            if cand.id in consumed:
                continue
            pair = _ordered(person.id, cand.id)
            if pair in scored:
                continue
            scored.add(pair)

            prob, signals = score_pair(
                candidate_from_person(person), candidate_from_person(cand), name_u_exact=name_u
            )
            decision = classify(prob)
            if decision == "new":
                continue

            if decision == "auto" and auto_merge:
                surviving_id, merged_id = await choose_survivor(session, person.id, cand.id)
                event = await merge_persons(
                    session, workspace_id=workspace_id, surviving_id=surviving_id,
                    merged_id=merged_id, reason="auto-merge (high confidence)",
                    decided_by="system", signals=signals,
                )
                consumed.add(merged_id)
                await _record_candidate(
                    session, workspace_id, pair, prob, signals,
                    status="confirmed", merge_event_id=event.id,
                )
                if merged_id == person.id:
                    break  # this person no longer exists as canonical
            else:
                await _record_candidate(session, workspace_id, pair, prob, signals, status="pending")

    await session.flush()


async def _record_candidate(
    session, workspace_id, pair, prob, signals, *, status, merge_event_id=None
) -> None:
    low, high = pair
    stmt = (
        pg_insert(MergeCandidate)
        .values(
            workspace_id=workspace_id, person_low_id=low, person_high_id=high,
            score=prob, signals=signals, status=status, merge_event_id=merge_event_id,
        )
        # Don't clobber an existing decision (e.g. a prior 'rejected' suppresses re-suggest).
        .on_conflict_do_nothing(index_elements=["workspace_id", "person_low_id", "person_high_id"])
    )
    await session.execute(stmt)


@register("enrich.organization")
async def handle_enrich_organization(session: AsyncSession, job: Job) -> None:
    org = await session.get(Organization, uuid.UUID(job.payload["organization_id"]))
    if org is None or not org.primary_domain or is_free_mail(org.primary_domain):
        return
    data = await harmonic.enrich_company(org.primary_domain)
    if data:
        org.enrichment = data
        await session.flush()


@register("enrich.person")
async def handle_enrich_person(session: AsyncSession, job: Job) -> None:
    person = await session.get(Person, uuid.UUID(job.payload["person_id"]))
    if person is None or not person.primary_email:
        return
    domain = extract_domain(person.primary_email)
    if is_free_mail(domain):
        # Still enrich the person, but skip orgs on free-mail domains.
        pass
    data = await harmonic.enrich_person(person.primary_email)
    if data:
        person.enrichment = data
        await session.flush()
