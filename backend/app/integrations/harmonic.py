"""Harmonic enrichment client (thin, deferred behind solid resolution).

VC-native enrichment for organizations/people. Gated on ``HARMONIC_API_KEY``: with no
key it no-ops (returns None) so the pipeline runs without it. Response shapes are read
defensively by callers and stored verbatim in the ``enrichment`` JSONB column.
"""

from __future__ import annotations

import logging

import httpx

from app.core.config import settings

logger = logging.getLogger("crm.harmonic")
_BASE = "https://api.harmonic.ai"


async def enrich_company(domain: str) -> dict | None:
    if not settings.harmonic_api_key or not domain:
        return None
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(
            f"{_BASE}/companies",
            headers={"apikey": settings.harmonic_api_key},
            params={"website_domain": domain},
        )
        if r.status_code >= 400:
            logger.warning("harmonic company enrich failed: %s", r.status_code)
            return None
        return r.json()


async def enrich_person(email: str) -> dict | None:
    if not settings.harmonic_api_key or not email:
        return None
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(
            f"{_BASE}/persons",
            headers={"apikey": settings.harmonic_api_key},
            params={"email": email},
        )
        if r.status_code >= 400:
            logger.warning("harmonic person enrich failed: %s", r.status_code)
            return None
        return r.json()
