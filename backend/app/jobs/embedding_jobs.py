"""Embedding job: vectorize raw content for semantic search.

``embed.raw`` loads a raw row, extracts its text (email body / calendar description /
transcript), chunks it, embeds the chunks, and upserts document_embedding rows. The
process pipelines enqueue this after writing an interaction, via :func:`enqueue_embedding`.
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.calendar import parse_event
from app.integrations.embeddings import embed_texts
from app.integrations.gmail import parse_message
from app.integrations.recall import parse_transcript
from app.jobs import queue
from app.jobs.registry import register
from app.models.core import DocumentEmbedding
from app.models.ops import Job
from app.models.raw import RawCalendarEvent, RawEmail, RawRecording

logger = logging.getLogger("crm.jobs.embedding")

_CHUNK_CHARS = 1500
_MAX_CHUNKS = 20


async def enqueue_embedding(
    session: AsyncSession, *, workspace_id: uuid.UUID, raw_table: str, raw_id: uuid.UUID
) -> None:
    await queue.enqueue(
        session, type="embed.raw",
        payload={"raw_table": raw_table, "raw_id": str(raw_id)},
        workspace_id=workspace_id,
    )


def _chunk(text: str) -> list[str]:
    text = (text or "").strip()
    if not text:
        return []
    return [text[i : i + _CHUNK_CHARS] for i in range(0, len(text), _CHUNK_CHARS)][:_MAX_CHUNKS]


async def _extract_text(session: AsyncSession, raw_table: str, raw_id: uuid.UUID) -> tuple[uuid.UUID, str] | None:
    """Return (workspace_id, text) for a raw row, or None if not found/empty."""
    if raw_table == "raw_email":
        raw = await session.get(RawEmail, raw_id)
        if raw is None:
            return None
        p = parse_message(raw.payload)
        return raw.workspace_id, "\n".join(filter(None, [p.subject, p.body_text or p.snippet]))
    if raw_table == "raw_calendar_event":
        raw = await session.get(RawCalendarEvent, raw_id)
        if raw is None:
            return None
        p = parse_event(raw.payload)
        return raw.workspace_id, "\n".join(filter(None, [p.summary, p.description]))
    if raw_table == "raw_recording":
        raw = await session.get(RawRecording, raw_id)
        if raw is None:
            return None
        p = parse_transcript(raw.transcript, raw.participants)
        title = (raw.meta or {}).get("title")
        return raw.workspace_id, "\n".join(filter(None, [title, p.text]))
    return None


@register("embed.raw")
async def handle_embed_raw(session: AsyncSession, job: Job) -> None:
    raw_table = job.payload["raw_table"]
    raw_id = uuid.UUID(job.payload["raw_id"])

    result = await _extract_text(session, raw_table, raw_id)
    if result is None:
        return
    workspace_id, text = result
    chunks = _chunk(text)
    if not chunks:
        return

    vectors = await embed_texts(chunks)
    for idx, (chunk, vec) in enumerate(zip(chunks, vectors)):
        await session.execute(
            pg_insert(DocumentEmbedding)
            .values(
                workspace_id=workspace_id, raw_table=raw_table, raw_id=raw_id,
                chunk_index=idx, content=chunk, embedding=vec,
            )
            .on_conflict_do_update(
                index_elements=["workspace_id", "raw_table", "raw_id", "chunk_index"],
                set_={"content": chunk, "embedding": vec},
            )
        )
    await session.flush()
