"""Unit tests for Recall transcript parsing (no DB / no network)."""

from __future__ import annotations

from app.integrations.recall import parse_transcript


def test_parse_segments_with_participant_email_map():
    transcript = {
        "segments": [
            {"speaker": "Jane Doe", "words": [{"text": "Hello"}, {"text": "team"}]},
            {"speaker": "Bob", "text": "Hi there"},
            {"speaker": "Jane Doe", "text": "Let's start"},
        ]
    }
    participants = [
        {"name": "Jane Doe", "email": "jane@acme.com"},
        {"name": "Bob", "email": "bob@beta.io"},
    ]
    parsed = parse_transcript(transcript, participants)

    by_name = {s.name: s.email for s in parsed.speakers}
    assert by_name == {"Jane Doe": "jane@acme.com", "Bob": "bob@beta.io"}  # distinct speakers
    assert "Jane Doe: Hello team" in parsed.text
    assert "Bob: Hi there" in parsed.text


def test_parse_list_form_and_missing_email():
    transcript = [{"speaker": "Carol", "text": "Notes"}]
    parsed = parse_transcript(transcript, participants=None)
    assert len(parsed.speakers) == 1
    assert parsed.speakers[0].name == "Carol"
    assert parsed.speakers[0].email is None


def test_parse_empty():
    parsed = parse_transcript(None, None)
    assert parsed.speakers == [] and parsed.text == ""
