"""Unit tests for Gmail message parsing (no DB / no network)."""

from __future__ import annotations

import base64


def _b64(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode()).decode()


def _sample_message() -> dict:
    return {
        "id": "msg-1",
        "threadId": "thr-1",
        "historyId": "12345",
        "internalDate": "1700000000000",  # ms epoch
        "snippet": "hello there",
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [
                {"name": "From", "value": '"Jane Doe" <jane@acme.com>'},
                {"name": "To", "value": "Bob <bob@beta.io>, carol@acme.com"},
                {"name": "Cc", "value": "dave@gmail.com"},
                {"name": "Subject", "value": "Project kickoff"},
            ],
            "parts": [
                {"mimeType": "text/plain", "body": {"data": _b64("Plain body text")}},
                {"mimeType": "text/html", "body": {"data": _b64("<p>html</p>")}},
            ],
        },
    }


def test_parse_message_full():
    from app.integrations.gmail import parse_message

    parsed = parse_message(_sample_message())
    assert parsed.gmail_message_id == "msg-1"
    assert parsed.gmail_thread_id == "thr-1"
    assert parsed.history_id == "12345"
    assert parsed.subject == "Project kickoff"
    assert parsed.from_name == "Jane Doe"
    assert parsed.from_email == "jane@acme.com"
    assert ("Bob", "bob@beta.io") in parsed.to
    assert (None, "carol@acme.com") in parsed.to
    assert parsed.cc == [(None, "dave@gmail.com")]
    assert parsed.body_text == "Plain body text"
    assert parsed.occurred_at is not None and parsed.occurred_at.year == 2023
