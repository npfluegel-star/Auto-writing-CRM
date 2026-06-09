"""Unit tests for Calendar event parsing (no DB / no network)."""

from __future__ import annotations

from app.integrations.calendar import parse_event


def _event() -> dict:
    return {
        "id": "evt-1",
        "status": "confirmed",
        "summary": "Design review",
        "description": "Walk through the mocks.",
        "start": {"dateTime": "2026-06-08T10:00:00-07:00"},
        "end": {"dateTime": "2026-06-08T11:00:00-07:00"},
        "organizer": {"email": "jane@acme.com", "displayName": "Jane Doe"},
        "attendees": [
            {"email": "jane@acme.com", "displayName": "Jane Doe", "organizer": True},
            {"email": "bob@beta.io", "displayName": "Bob"},
            {"email": "room-1@resource.calendar.google.com", "resource": True},
        ],
    }


def test_parse_event_fields_and_resource_exclusion():
    parsed = parse_event(_event())
    assert parsed.gcal_event_id == "evt-1"
    assert parsed.summary == "Design review"
    assert parsed.description == "Walk through the mocks."
    assert parsed.is_cancelled is False
    assert parsed.organizer is not None and parsed.organizer.email == "jane@acme.com"
    emails = {a.email for a in parsed.attendees}
    assert emails == {"jane@acme.com", "bob@beta.io"}  # meeting room excluded
    assert parsed.occurred_at is not None and parsed.occurred_at.tzinfo is not None


def test_parse_all_day_event():
    parsed = parse_event({"id": "e2", "status": "confirmed", "start": {"date": "2026-06-08"}})
    assert parsed.occurred_at is not None
    assert parsed.occurred_at.hour == 0


def test_parse_cancelled_event():
    parsed = parse_event({"id": "e3", "status": "cancelled"})
    assert parsed.is_cancelled is True
