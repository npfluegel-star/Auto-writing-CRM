"""Core CRM layer: resolved, deduplicated, normalized data the UI reads.

The entity-resolution data model is the centerpiece. We never write a raw observation
straight onto a canonical entity. Instead:

- ``person`` / ``organization`` are canonical entities.
- ``person_identifier`` / ``org_identifier`` hold strong keys (emails, domains).
- ``person_mention`` / ``org_mention`` capture *every* raw observation, append-only.
- ``resolution_decision`` is an append-only audit log of mention -> entity decisions.
- ``merge_event`` records reversible merges of two canonical entities.

Because canonical entities are decoupled from observations and every decision is
logged, the pipeline is fully idempotent and re-runnable: improving a prompt or the
match model means re-reading mentions and writing new decisions, with no data loss.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import CITEXT, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column
from pgvector.sqlalchemy import Vector

from app.core.config import EMBEDDING_DIM
from app.core.db import Base
from app.models.base import OwnedMixin, TimestampMixin, WorkspaceMixin, uuid_pk

# --- Controlled vocabularies (kept as strings to avoid enum-migration friction) ---

# Interaction types. ``call`` and ``sms`` are deferred slots (build nothing now).
INTERACTION_TYPES = ("email", "meeting", "call", "sms", "note")
PARTICIPANT_ROLES = ("sender", "recipient", "cc", "attendee", "speaker", "organizer")
RESOLUTION_METHODS = (
    "deterministic_email",
    "probabilistic",
    "human_confirm",
    "created_new",
)
MENTION_TYPES = ("person", "org")


# --------------------------------------------------------------------------- #
# Canonical entities
# --------------------------------------------------------------------------- #
class Organization(Base, TimestampMixin, OwnedMixin):
    __tablename__ = "organization"

    id: Mapped[uuid.UUID] = uuid_pk()
    name: Mapped[str] = mapped_column(String(300), nullable=False)
    primary_domain: Mapped[str | None] = mapped_column(String(255), nullable=True)
    enrichment: Mapped[dict | None] = mapped_column(JSONB, nullable=True)  # Harmonic (Phase 5)


class Person(Base, TimestampMixin, OwnedMixin):
    __tablename__ = "person"
    __table_args__ = (
        # Trigram index for fuzzy candidate blocking on names (Phase 5 resolution).
        Index("ix_person_name_trgm", "display_name", postgresql_using="gin",
              postgresql_ops={"display_name": "gin_trgm_ops"}),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    display_name: Mapped[str | None] = mapped_column(String(300), nullable=True)
    primary_email: Mapped[str | None] = mapped_column(CITEXT, nullable=True)
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organization.id", ondelete="SET NULL"), nullable=True, index=True
    )
    enrichment: Mapped[dict | None] = mapped_column(JSONB, nullable=True)  # Harmonic (Phase 5)

    # Refreshed on every write; drives reconnect nudges (Phase 6).
    last_interaction_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )

    # When two people are merged, the non-surviving row keeps merged_into_id pointing at
    # the survivor (reversible — the row is never destroyed). Reads exclude merged rows.
    merged_into_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("person.id", ondelete="SET NULL"), nullable=True, index=True
    )


# --------------------------------------------------------------------------- #
# Identifiers (strong keys) — the deterministic resolution anchors
# --------------------------------------------------------------------------- #
class PersonIdentifier(Base, TimestampMixin, WorkspaceMixin):
    """Email addresses for a person. A person may hold many; an email maps to one person."""

    __tablename__ = "person_identifier"
    __table_args__ = (
        UniqueConstraint("workspace_id", "email", name="uq_person_identifier_email"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    person_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("person.id", ondelete="CASCADE"), nullable=False, index=True
    )
    email: Mapped[str] = mapped_column(CITEXT, nullable=False)
    source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    first_seen: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OrgIdentifier(Base, TimestampMixin, WorkspaceMixin):
    """Email domains for an organization (free-mail domains are skipped, never stored here)."""

    __tablename__ = "org_identifier"
    __table_args__ = (
        UniqueConstraint("workspace_id", "domain", name="uq_org_identifier_domain"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organization.id", ondelete="CASCADE"), nullable=False, index=True
    )
    domain: Mapped[str] = mapped_column(CITEXT, nullable=False)
    source: Mapped[str | None] = mapped_column(String(32), nullable=True)


# --------------------------------------------------------------------------- #
# Mentions (observations) — append-only, resolved later
# --------------------------------------------------------------------------- #
class PersonMention(Base, TimestampMixin, WorkspaceMixin):
    """Every raw observation of a person. A bare spoken name lives here unresolved and
    never auto-creates a person."""

    __tablename__ = "person_mention"
    __table_args__ = (
        Index("ix_person_mention_unresolved", "workspace_id", "resolved_person_id"),
        Index("ix_person_mention_name_trgm", "observed_name", postgresql_using="gin",
              postgresql_ops={"observed_name": "gin_trgm_ops"}),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    observed_name: Mapped[str | None] = mapped_column(String(300), nullable=True)
    observed_email: Mapped[str | None] = mapped_column(CITEXT, nullable=True, index=True)
    role: Mapped[str | None] = mapped_column(String(32), nullable=True)

    # Backpointer to the raw row this observation came from.
    raw_table: Mapped[str] = mapped_column(String(64), nullable=False)
    raw_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)

    resolved_person_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("person.id", ondelete="SET NULL"), nullable=True, index=True
    )


class OrgMention(Base, TimestampMixin, WorkspaceMixin):
    __tablename__ = "org_mention"
    __table_args__ = (
        Index("ix_org_mention_name_trgm", "observed_name", postgresql_using="gin",
              postgresql_ops={"observed_name": "gin_trgm_ops"}),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    observed_name: Mapped[str | None] = mapped_column(String(300), nullable=True)
    observed_domain: Mapped[str | None] = mapped_column(CITEXT, nullable=True, index=True)
    raw_table: Mapped[str] = mapped_column(String(64), nullable=False)
    raw_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)

    resolved_org_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organization.id", ondelete="SET NULL"), nullable=True, index=True
    )


# --------------------------------------------------------------------------- #
# Resolution audit + reversible merges
# --------------------------------------------------------------------------- #
class ResolutionDecision(Base, TimestampMixin, WorkspaceMixin):
    """Append-only log of how each mention resolved to a canonical entity."""

    __tablename__ = "resolution_decision"
    __table_args__ = (
        Index("ix_resolution_decision_mention", "mention_type", "mention_id"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    mention_type: Mapped[str] = mapped_column(String(8), nullable=False)  # person | org
    mention_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    entity_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    method: Mapped[str] = mapped_column(String(32), nullable=False)
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    signals: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # 'system' for automated decisions, or the deciding user's id (as text) for human confirms.
    decided_by: Mapped[str] = mapped_column(String(64), nullable=False, default="system")
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class MergeEvent(Base, TimestampMixin, WorkspaceMixin):
    """Reversible merge of two canonical entities. Merging repoints identifiers/mentions;
    rows are never destroyed, so a merge can be undone."""

    __tablename__ = "merge_event"

    id: Mapped[uuid.UUID] = uuid_pk()
    entity_type: Mapped[str] = mapped_column(String(8), nullable=False)  # person | org
    surviving_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    merged_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    signals: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    decided_by: Mapped[str] = mapped_column(String(64), nullable=False, default="system")
    undone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MergeCandidate(Base, TimestampMixin, WorkspaceMixin):
    """A scored duplicate-person pair awaiting human confirmation (the merge queue).

    Created when probabilistic scoring lands in the mid 'confirm' band. Confirming
    performs a reversible merge; rejecting records a not-a-match so the pair is not
    re-suggested.
    """

    __tablename__ = "merge_candidate"
    __table_args__ = (
        UniqueConstraint("workspace_id", "person_low_id", "person_high_id", name="uq_merge_candidate_pair"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    # Ordered (low, high) by UUID so a pair is stored once regardless of discovery order.
    person_low_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("person.id", ondelete="CASCADE"), nullable=False, index=True
    )
    person_high_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("person.id", ondelete="CASCADE"), nullable=False, index=True
    )
    score: Mapped[float] = mapped_column(Float, nullable=False)
    signals: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending", index=True)
    # Set when confirmed, linking to the reversible merge that was performed.
    merge_event_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)


# --------------------------------------------------------------------------- #
# Interactions + participants + action items
# --------------------------------------------------------------------------- #
class Interaction(Base, TimestampMixin, OwnedMixin):
    """One row per email / calendar event / recording. Always carries a backpointer to
    the raw row it was derived from (the audit trail)."""

    __tablename__ = "interaction"
    __table_args__ = (
        UniqueConstraint("workspace_id", "raw_table", "raw_id", name="uq_interaction_raw"),
        Index("ix_interaction_occurred", "workspace_id", "occurred_at"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    type: Mapped[str] = mapped_column(String(16), nullable=False)

    raw_table: Mapped[str] = mapped_column(String(64), nullable=False)
    raw_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)

    occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    subject: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    sentiment: Mapped[str | None] = mapped_column(String(16), nullable=True)
    topics: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class InteractionParticipant(Base, TimestampMixin, WorkspaceMixin):
    __tablename__ = "interaction_participant"
    __table_args__ = (
        UniqueConstraint(
            "interaction_id", "person_id", "role", name="uq_interaction_participant"
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    interaction_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("interaction.id", ondelete="CASCADE"), nullable=False, index=True
    )
    person_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("person.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[str | None] = mapped_column(String(32), nullable=True)


class ActionItem(Base, TimestampMixin, OwnedMixin):
    __tablename__ = "action_item"

    id: Mapped[uuid.UUID] = uuid_pk()
    interaction_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("interaction.id", ondelete="SET NULL"), nullable=True, index=True
    )
    assignee_person_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("person.id", ondelete="SET NULL"), nullable=True
    )
    description: Mapped[str] = mapped_column(Text, nullable=False)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")


# --------------------------------------------------------------------------- #
# Deferred slots (stubs only — build nothing now)
# --------------------------------------------------------------------------- #
class Deal(Base, TimestampMixin, OwnedMixin):
    """Stub. Do not build sales-pipeline depth until the sales use case is real."""

    __tablename__ = "deal"

    id: Mapped[uuid.UUID] = uuid_pk()
    name: Mapped[str] = mapped_column(String(300), nullable=False)
    stage: Mapped[str | None] = mapped_column(String(64), nullable=True)
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("organization.id", ondelete="SET NULL"), nullable=True
    )
    amount: Mapped[float | None] = mapped_column(Float, nullable=True)


class Intro(Base, TimestampMixin, OwnedMixin):
    """Stub for the favor/intro tracker (Phase 6)."""

    __tablename__ = "intro"

    id: Mapped[uuid.UUID] = uuid_pk()
    from_person_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("person.id", ondelete="SET NULL"), nullable=True
    )
    to_person_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("person.id", ondelete="SET NULL"), nullable=True
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")


# --------------------------------------------------------------------------- #
# Semantic search (Phase 6)
# --------------------------------------------------------------------------- #
class DocumentEmbedding(Base, TimestampMixin, WorkspaceMixin):
    """A vector embedding of a chunk of raw content (email body / transcript / event).

    Points back to the raw row so a search hit can be traced to its source and joined to
    the resolved interaction. Idempotent on (raw_table, raw_id, chunk_index).
    """

    __tablename__ = "document_embedding"
    __table_args__ = (
        UniqueConstraint("workspace_id", "raw_table", "raw_id", "chunk_index",
                         name="uq_document_embedding_chunk"),
        # HNSW index for fast cosine ANN search.
        Index("ix_document_embedding_vec", "embedding", postgresql_using="hnsw",
              postgresql_with={"m": 16, "ef_construction": 64},
              postgresql_ops={"embedding": "vector_cosine_ops"}),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    raw_table: Mapped[str] = mapped_column(String(64), nullable=False)
    raw_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    chunk_index: Mapped[int] = mapped_column(default=0, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIM), nullable=False)
