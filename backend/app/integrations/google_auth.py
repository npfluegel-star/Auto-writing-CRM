"""Google OAuth token management.

Holds a valid access token for a user, refreshing it from the stored refresh token when
it is near expiry, and persisting the refreshed token material back onto the user row.
"""

from __future__ import annotations

import time

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.tenancy import AppUser

TOKEN_URL = "https://oauth2.googleapis.com/token"
_EXPIRY_SKEW_SECONDS = 120


class GoogleAuthError(RuntimeError):
    pass


async def get_access_token(session: AsyncSession, user: AppUser) -> str:
    """Return a valid Google access token, refreshing in place if needed."""
    tokens = dict(user.google_tokens or {})
    if not tokens:
        raise GoogleAuthError(f"user {user.id} has no Google tokens")

    expires_at = tokens.get("expires_at")
    access_token = tokens.get("access_token")
    if access_token and expires_at and time.time() < (expires_at - _EXPIRY_SKEW_SECONDS):
        return access_token

    refresh_token = tokens.get("refresh_token")
    if not refresh_token:
        raise GoogleAuthError(f"user {user.id} has no refresh token; re-consent required")

    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(
            TOKEN_URL,
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret,
            },
        )
    if resp.status_code != 200:
        raise GoogleAuthError(f"token refresh failed: {resp.status_code} {resp.text}")

    data = resp.json()
    tokens["access_token"] = data["access_token"]
    tokens["expires_at"] = time.time() + data.get("expires_in", 3600)
    # Google does not return a new refresh token on refresh; keep the existing one.
    user.google_tokens = tokens
    await session.flush()
    return tokens["access_token"]
