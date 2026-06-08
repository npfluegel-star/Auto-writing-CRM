"""Tenancy models: workspace and user.

For personal use there is exactly one workspace. The model is multi-tenant from day
one so extending to a small team later is cheap rather than a painful retrofit.
"""

from __future__ import annotations

import uuid

from sqlalchemy import ForeignKey, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import CITEXT, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.base import TimestampMixin, uuid_pk


class Workspace(Base, TimestampMixin):
    __tablename__ = "workspace"

    id: Mapped[uuid.UUID] = uuid_pk()
    name: Mapped[str] = mapped_column(String(200), nullable=False)


class AppUser(Base, TimestampMixin):
    """A human who logs in. ``app_user`` avoids clashing with the SQL ``user`` keyword."""

    __tablename__ = "app_user"
    __table_args__ = (UniqueConstraint("workspace_id", "email", name="uq_user_workspace_email"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspace.id", ondelete="CASCADE"), nullable=False, index=True
    )
    email: Mapped[str] = mapped_column(CITEXT, nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(200), nullable=True)

    # Google OAuth identity + token material (Phase 2 populates tokens).
    google_subject: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    google_tokens: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
