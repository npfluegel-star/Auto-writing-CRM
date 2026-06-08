"""Session helpers.

v1 uses a server-side session cookie (Starlette ``SessionMiddleware``, signed with
``SECRET_KEY``) storing the logged-in user's id. This keeps auth simple for the
single-user case while leaving room to move to JWTs or a token store later.
"""

from __future__ import annotations

import uuid

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.models.tenancy import AppUser

SESSION_USER_KEY = "user_id"


def login_user(request: Request, user: AppUser) -> None:
    request.session[SESSION_USER_KEY] = str(user.id)


def logout_user(request: Request) -> None:
    request.session.pop(SESSION_USER_KEY, None)


async def get_current_user(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> AppUser:
    raw_id = request.session.get(SESSION_USER_KEY)
    if not raw_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    user = await session.get(AppUser, uuid.UUID(raw_id))
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unknown user")
    return user
