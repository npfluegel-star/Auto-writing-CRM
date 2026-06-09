"""Candidate blocking — cheap, indexed generation of plausible match candidates.

Uses the pg_trgm GIN index on ``person.display_name``: the ``%`` operator is
index-backed and restricts to trigram-similar names, then ``similarity()`` orders them.
This keeps scoring O(small) instead of comparing against every person.

Helpers here build :class:`~app.resolution.scoring.Candidate` objects (with the primary
email's domain/local-part) so the scorer can run on the blocked set.
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.core import Person
from app.resolution.normalize import extract_domain, is_free_mail
from app.resolution.scoring import Candidate

# Trigram similarity floor for a name to be considered a candidate at all.
_TRGM_THRESHOLD = 0.3


def candidate_from_person(person: Person) -> Candidate:
    domain = extract_domain(person.primary_email)
    if is_free_mail(domain):
        domain = None
    local = person.primary_email.split("@", 1)[0] if person.primary_email else None
    return Candidate(
        person_id=person.id,
        name=person.display_name,
        domain=domain,
        org_id=person.organization_id,
        email_local=local,
    )


async def block_candidates(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    name: str | None,
    exclude_id: uuid.UUID | None = None,
    limit: int = 25,
) -> list[Person]:
    """Return trigram-similar, non-merged people in the workspace as match candidates."""
    if not name:
        return []
    sim = func.similarity(Person.display_name, name)
    stmt = (
        select(Person)
        .where(
            Person.workspace_id == workspace_id,
            Person.merged_into_id.is_(None),
            Person.display_name.isnot(None),
            Person.display_name.op("%")(name),  # index-backed trigram filter
        )
        .order_by(sim.desc())
        .limit(limit)
    )
    if exclude_id is not None:
        stmt = stmt.where(Person.id != exclude_id)
    return list((await session.execute(stmt)).scalars().all())


async def name_frequency_u(
    session: AsyncSession, *, workspace_id: uuid.UUID, name: str | None
) -> float:
    """Term-frequency-adjusted ``u`` for an exact name agreement.

    Estimates P(two independent non-matching records both carry this exact name) as the
    squared in-workspace frequency of the name (independence approximation), floored so a
    rare name still yields a small but non-degenerate u. Common names → larger u → the
    name agreement counts for much less.
    """
    if not name:
        return 0.0008
    total = (
        await session.execute(
            select(func.count()).select_from(Person).where(
                Person.workspace_id == workspace_id, Person.merged_into_id.is_(None)
            )
        )
    ).scalar_one()
    if total <= 1:
        return 0.0008
    same = (
        await session.execute(
            select(func.count()).select_from(Person).where(
                Person.workspace_id == workspace_id,
                Person.merged_into_id.is_(None),
                func.lower(Person.display_name) == name.lower(),
            )
        )
    ).scalar_one()
    return max(0.0008, (same / total) ** 2)
