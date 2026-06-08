"""Shared column types and mixins for all models.

Conventions used across the schema:
- UUID primary keys, generated application-side (``uuid4``) for portability.
- ``created_at`` / ``updated_at`` on every row.
- ``workspace_id`` on every business row (multi-tenant from day one).
- ``owner_user_id`` on relationship-bearing rows (stamped, workspace-visible).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column


def uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


class TimestampMixin:
    """Adds created_at / updated_at managed by the database clock."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class WorkspaceMixin:
    """Every business row carries the owning workspace."""

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("workspace.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )


class OwnedMixin(WorkspaceMixin):
    """Relationship-bearing rows additionally track which user owns the relationship.

    Rows remain workspace-visible in v1; per-user visibility filtering is deferred
    to the team era (see plan). The column exists now so it is never retrofit.
    """

    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("app_user.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
