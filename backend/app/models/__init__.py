"""ORM models, grouped by the three logical layers.

Importing this package imports every model module so that
``app.core.db.Base.metadata`` is fully populated — Alembic autogenerate and
``create_all`` both rely on this side effect.
"""

from app.models import core, ops, raw, tenancy  # noqa: F401

__all__ = ["tenancy", "raw", "core", "ops"]
