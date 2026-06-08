"""Structured-output schemas for LLM extraction.

The model is always called with forced tool use so it returns a guaranteed JSON shape
(never prose to parse). These Pydantic models *are* the contract: their JSON schema is
handed to Anthropic as the tool's ``input_schema`` and the tool result is validated
back into them.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

Sentiment = Literal["positive", "neutral", "negative", "mixed"]


class ExtractedActionItem(BaseModel):
    description: str = Field(description="A concrete task or follow-up implied by the message.")
    assignee_name: str | None = Field(
        default=None, description="Name of the person responsible, if stated."
    )
    due_date: date | None = Field(default=None, description="Due date in ISO format, if stated.")


class ExtractionResult(BaseModel):
    summary: str = Field(description="A concise 1-3 sentence summary of the message.")
    sentiment: Sentiment = Field(description="Overall sentiment of the message.")
    topics: list[str] = Field(
        default_factory=list, description="Up to 5 short topic tags."
    )
    action_items: list[ExtractedActionItem] = Field(default_factory=list)


# The tool the model is forced to call. Keeping the name/desc here keeps the prompt and
# the schema in one place.
EXTRACTION_TOOL_NAME = "record_extraction"
EXTRACTION_TOOL_DESCRIPTION = (
    "Record the structured extraction of a message: summary, sentiment, topics, and any "
    "action items."
)


def extraction_tool_schema() -> dict:
    return {
        "name": EXTRACTION_TOOL_NAME,
        "description": EXTRACTION_TOOL_DESCRIPTION,
        "input_schema": ExtractionResult.model_json_schema(),
    }
