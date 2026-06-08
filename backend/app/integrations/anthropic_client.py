"""Anthropic extraction client.

Calls a Haiku-class model with **forced tool use** so the response is guaranteed to be
the ``ExtractionResult`` JSON shape. When no API key is configured (local dev / CI), it
returns a deterministic stub so the full pipeline still runs without network or spend.

The LLM is only ever invoked from inside a job handler, for judgment — never to move
data or trigger work (that is deterministic code's job).
"""

from __future__ import annotations

import logging

from app.core.config import settings
from app.schemas.extraction import (
    EXTRACTION_TOOL_NAME,
    ExtractionResult,
    extraction_tool_schema,
)

logger = logging.getLogger("crm.anthropic")

_SYSTEM = (
    "You extract structured CRM signal from a single message (email or meeting "
    "transcript). Be faithful to the text; do not invent action items or names that "
    "are not present. Always call the record_extraction tool."
)


def _stub(subject: str | None, body: str) -> ExtractionResult:
    """Deterministic fallback used when ANTHROPIC_API_KEY is unset."""
    summary = (subject or body or "").strip()[:280] or "(no content)"
    return ExtractionResult(summary=summary, sentiment="neutral", topics=[], action_items=[])


async def extract(*, subject: str | None, body: str) -> ExtractionResult:
    """Extract summary/sentiment/topics/action-items from a message."""
    if not settings.anthropic_api_key:
        logger.info("ANTHROPIC_API_KEY unset — using stub extraction")
        return _stub(subject, body)

    # Imported lazily so the dependency is only required when actually calling out.
    from anthropic import AsyncAnthropic

    client = AsyncAnthropic(api_key=settings.anthropic_api_key)
    content = f"Subject: {subject or '(none)'}\n\n{body}"
    message = await client.messages.create(
        model=settings.anthropic_extraction_model,
        max_tokens=1024,
        system=_SYSTEM,
        tools=[extraction_tool_schema()],
        tool_choice={"type": "tool", "name": EXTRACTION_TOOL_NAME},
        messages=[{"role": "user", "content": content}],
    )
    for block in message.content:
        if getattr(block, "type", None) == "tool_use" and block.name == EXTRACTION_TOOL_NAME:
            return ExtractionResult.model_validate(block.input)

    # Forced tool use should make this unreachable; stub rather than fail the job.
    logger.warning("No tool_use block returned; falling back to stub")
    return _stub(subject, body)
