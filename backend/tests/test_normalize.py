"""Unit tests for resolution normalization (no DB)."""

from __future__ import annotations

from app.resolution.normalize import (
    extract_domain,
    is_free_mail,
    normalize_email,
    normalize_name,
    parse_address,
)


def test_normalize_email_strips_tag_and_lowercases():
    assert normalize_email("Jane.Doe+newsletter@Acme.COM") == "jane.doe@acme.com"


def test_normalize_email_rejects_invalid():
    assert normalize_email("not-an-email") is None
    assert normalize_email("") is None
    assert normalize_email(None) is None


def test_extract_domain_and_free_mail():
    assert extract_domain("a@acme.com") == "acme.com"
    assert is_free_mail("gmail.com") is True
    assert is_free_mail("acme.com") is False


def test_parse_address_variants():
    assert parse_address('"Jane Doe" <jane@acme.com>') == ("Jane Doe", "jane@acme.com")
    assert parse_address("bob@acme.com") == (None, "bob@acme.com")
    assert parse_address("No Email Person") == ("No Email Person", None)


def test_normalize_name():
    assert normalize_name("  Jöhn   Doe ") == "john doe"
    assert normalize_name(None) is None
