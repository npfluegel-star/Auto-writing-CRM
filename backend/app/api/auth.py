"""Google OAuth login.

A single GCP OAuth app provides both login identity and the Gmail/Calendar read
scopes used for capture (Phase 2+), so login and capture-consent share one flow.
``access_type=offline`` + ``prompt=consent`` ensure a refresh token is issued.

On first login we create the user's workspace; subsequent logins reuse it (matched on
the stable Google subject id).
"""

from __future__ import annotations

from authlib.integrations.starlette_client import OAuth
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import get_session
from app.core.security import get_current_user, login_user, logout_user
from app.models.tenancy import AppUser, Workspace

router = APIRouter(prefix="/api/auth", tags=["auth"])

# Scopes: identity (openid/email/profile) + read-only Gmail and Calendar for capture.
GOOGLE_SCOPES = (
    "openid email profile "
    "https://www.googleapis.com/auth/gmail.readonly "
    "https://www.googleapis.com/auth/calendar.readonly"
)

oauth = OAuth()
oauth.register(
    name="google",
    client_id=settings.google_client_id,
    client_secret=settings.google_client_secret,
    server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
    client_kwargs={"scope": GOOGLE_SCOPES, "access_type": "offline", "prompt": "consent"},
)


@router.get("/google/login")
async def google_login(request: Request):
    return await oauth.google.authorize_redirect(request, settings.google_redirect_uri)


@router.get("/google/callback")
async def google_callback(request: Request, session: AsyncSession = Depends(get_session)):
    token = await oauth.google.authorize_access_token(request)
    userinfo = token.get("userinfo") or await oauth.google.userinfo(token=token)

    google_subject = userinfo["sub"]
    email = userinfo.get("email")
    display_name = userinfo.get("name")

    user = (
        await session.execute(select(AppUser).where(AppUser.google_subject == google_subject))
    ).scalar_one_or_none()

    if user is None:
        workspace = Workspace(name=f"{display_name or email}'s workspace")
        session.add(workspace)
        await session.flush()
        user = AppUser(
            workspace_id=workspace.id,
            email=email,
            display_name=display_name,
            google_subject=google_subject,
        )
        session.add(user)

    # Persist token material for later API access (refresh token only arrives on first
    # consent, so preserve an existing one if Google omits it on re-auth).
    existing = user.google_tokens or {}
    if not token.get("refresh_token") and existing.get("refresh_token"):
        token = {**token, "refresh_token": existing["refresh_token"]}
    user.google_tokens = dict(token)

    await session.commit()
    login_user(request, user)
    return RedirectResponse(url=settings.cors_origins[0] if settings.cors_origins else "/")


@router.post("/logout")
async def logout(request: Request):
    logout_user(request)
    return {"status": "ok"}


@router.get("/me")
async def me(user: AppUser = Depends(get_current_user)) -> dict:
    return {
        "id": str(user.id),
        "email": user.email,
        "display_name": user.display_name,
        "workspace_id": str(user.workspace_id),
        "google_connected": bool(user.google_tokens),
    }
