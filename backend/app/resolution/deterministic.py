"""Deterministic resolution: the email/domain anchor path.

An email address is a near-unique key, so it resolves (or creates) a person
confidently; the email domain resolves (or creates) an organization, skipping
free-mail domains. This is the high-confidence path that handles the large majority of
email/calendar records with no fuzzy step. Fuzzy/probabilistic scoring and the
human-confirm queue are layered on in Phase 5.

All helpers are idempotent: concurrent/retried calls converge on a single row via the
unique constraints (``ON CONFLICT DO NOTHING`` then re-select).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.core import Organization, OrgIdentifier, Person, PersonIdentifier
from app.resolution.normalize import extract_domain, is_free_mail, normalize_email


@dataclass
class ResolveResult:
    entity_id: uuid.UUID
    created: bool
    method: str  # "deterministic_email" | "created_new"


def _org_name_from_domain(domain: str) -> str:
    """Best-effort human name from a domain (acme.com -> Acme). Enrichment refines later."""
    label = domain.split(".")[0]
    return label.replace("-", " ").title() or domain


async def get_or_create_org(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    domain: str,
    owner_user_id: uuid.UUID | None = None,
) -> ResolveResult | None:
    """Resolve an organization by email domain. Returns None for free-mail domains."""
    domain = domain.lower()
    if is_free_mail(domain):
        return None

    existing = (
        await session.execute(
            select(OrgIdentifier).where(
                OrgIdentifier.workspace_id == workspace_id, OrgIdentifier.domain == domain
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return ResolveResult(entity_id=existing.organization_id, created=False, method="deterministic_email")

    org = Organization(workspace_id=workspace_id, name=_org_name_from_domain(domain),
                        primary_domain=domain, owner_user_id=owner_user_id)
    session.add(org)
    await session.flush()

    # Insert the identifier; if a concurrent worker beat us, fall back to its row.
    stmt = (
        pg_insert(OrgIdentifier)
        .values(workspace_id=workspace_id, organization_id=org.id, domain=domain, source="email")
        .on_conflict_do_nothing(index_elements=["workspace_id", "domain"])
    )
    await session.execute(stmt)
    winner = (
        await session.execute(
            select(OrgIdentifier).where(
                OrgIdentifier.workspace_id == workspace_id, OrgIdentifier.domain == domain
            )
        )
    ).scalar_one()
    if winner.organization_id != org.id:
        await session.delete(org)  # lost the race; drop our duplicate org
        return ResolveResult(entity_id=winner.organization_id, created=False, method="deterministic_email")
    return ResolveResult(entity_id=org.id, created=True, method="created_new")


async def get_or_create_person(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    email: str,
    observed_name: str | None = None,
    owner_user_id: uuid.UUID | None = None,
) -> ResolveResult:
    """Resolve (or create) a person by email, and link their organization by domain."""
    norm = normalize_email(email)
    if norm is None:
        raise ValueError(f"cannot resolve person from invalid email {email!r}")

    existing = (
        await session.execute(
            select(PersonIdentifier).where(
                PersonIdentifier.workspace_id == workspace_id, PersonIdentifier.email == norm
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        await _backfill_person_fields(session, existing.person_id, observed_name, norm)
        return ResolveResult(entity_id=existing.person_id, created=False, method="deterministic_email")

    org = await get_or_create_org(
        session, workspace_id=workspace_id, domain=extract_domain(norm) or "", owner_user_id=owner_user_id
    )
    person = Person(
        workspace_id=workspace_id,
        display_name=observed_name,
        primary_email=norm,
        organization_id=org.entity_id if org else None,
        owner_user_id=owner_user_id,
    )
    session.add(person)
    await session.flush()

    stmt = (
        pg_insert(PersonIdentifier)
        .values(workspace_id=workspace_id, person_id=person.id, email=norm, source="email")
        .on_conflict_do_nothing(index_elements=["workspace_id", "email"])
    )
    await session.execute(stmt)
    winner = (
        await session.execute(
            select(PersonIdentifier).where(
                PersonIdentifier.workspace_id == workspace_id, PersonIdentifier.email == norm
            )
        )
    ).scalar_one()
    if winner.person_id != person.id:
        await session.delete(person)
        return ResolveResult(entity_id=winner.person_id, created=False, method="deterministic_email")
    return ResolveResult(entity_id=person.id, created=True, method="created_new")


async def _backfill_person_fields(
    session: AsyncSession, person_id: uuid.UUID, observed_name: str | None, email: str
) -> None:
    """Fill in a display name / primary email if we learned one and it was missing."""
    person = await session.get(Person, person_id)
    if person is None:
        return
    if observed_name and not person.display_name:
        person.display_name = observed_name
    if not person.primary_email:
        person.primary_email = email
