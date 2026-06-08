"""Gmail REST client + message parsing.

A thin async wrapper over the Gmail API using the stored OAuth access token. Covers the
two sync paths (full pagination via ``messages.list`` and incremental via
``history.list``), message fetch, and the ``watch``/``stop`` calls used for push.

Parsing helpers are pure functions (no I/O) so they are unit-testable without network.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass, field
from datetime import datetime, timezone

import httpx

from app.resolution.normalize import parse_address

API_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"


class HistoryIdExpired(Exception):
    """Raised when ``history.list`` returns 404 — the cursor is stale and the caller
    must fall back to a full sync."""


@dataclass
class ParsedEmail:
    gmail_message_id: str
    gmail_thread_id: str | None
    history_id: str | None
    subject: str | None
    occurred_at: datetime | None
    from_name: str | None
    from_email: str | None
    to: list[tuple[str | None, str | None]] = field(default_factory=list)
    cc: list[tuple[str | None, str | None]] = field(default_factory=list)
    snippet: str | None = None
    body_text: str | None = None


class GmailClient:
    def __init__(self, access_token: str):
        self._headers = {"Authorization": f"Bearer {access_token}"}

    async def _get(self, client: httpx.AsyncClient, path: str, **params) -> httpx.Response:
        return await client.get(f"{API_BASE}{path}", headers=self._headers, params=params)

    async def get_profile(self) -> dict:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await self._get(c, "/profile")
            r.raise_for_status()
            return r.json()

    async def list_message_ids(self, page_token: str | None = None, query: str | None = None) -> dict:
        """One page of ``messages.list`` (full-sync path)."""
        params: dict = {"maxResults": 100}
        if page_token:
            params["pageToken"] = page_token
        if query:
            params["q"] = query
        async with httpx.AsyncClient(timeout=30) as c:
            r = await self._get(c, "/messages", **params)
            r.raise_for_status()
            return r.json()

    async def list_history(self, start_history_id: str, page_token: str | None = None) -> dict:
        """One page of ``history.list`` (incremental path).

        Raises :class:`HistoryIdExpired` on HTTP 404 so the caller can perform a full
        re-sync and re-initialize the cursor.
        """
        params: dict = {"startHistoryId": start_history_id, "historyTypes": "messageAdded"}
        if page_token:
            params["pageToken"] = page_token
        async with httpx.AsyncClient(timeout=30) as c:
            r = await self._get(c, "/history", **params)
            if r.status_code == 404:
                raise HistoryIdExpired(start_history_id)
            r.raise_for_status()
            return r.json()

    async def get_message(self, message_id: str) -> dict:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await self._get(c, f"/messages/{message_id}", format="full")
            r.raise_for_status()
            return r.json()

    async def watch(self, topic_name: str, label_ids: list[str] | None = None) -> dict:
        body = {"topicName": topic_name, "labelIds": label_ids or ["INBOX", "SENT"]}
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(f"{API_BASE}/watch", headers=self._headers, json=body)
            r.raise_for_status()
            return r.json()

    async def stop(self) -> None:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(f"{API_BASE}/stop", headers=self._headers)
            r.raise_for_status()


# --------------------------------------------------------------------------- #
# Pure parsing helpers
# --------------------------------------------------------------------------- #
def _b64url_decode(data: str) -> str:
    try:
        return base64.urlsafe_b64decode(data.encode("utf-8")).decode("utf-8", "replace")
    except (binascii.Error, ValueError):
        return ""


def _headers_map(payload: dict) -> dict[str, str]:
    return {h["name"].lower(): h.get("value", "") for h in payload.get("headers", [])}


def _extract_body_text(payload: dict) -> str | None:
    """Walk the MIME tree and return the first text/plain body (falling back to html)."""
    mime = payload.get("mimeType", "")
    body = payload.get("body", {})
    if mime == "text/plain" and body.get("data"):
        return _b64url_decode(body["data"])

    html_fallback: str | None = None
    for part in payload.get("parts", []) or []:
        text = _extract_body_text(part)
        if text and part.get("mimeType") == "text/plain":
            return text
        if text and html_fallback is None:
            html_fallback = text
    if mime == "text/html" and body.get("data"):
        return _b64url_decode(body["data"])
    return html_fallback


def _parse_address_list(raw: str) -> list[tuple[str | None, str | None]]:
    if not raw:
        return []
    # Naive split on commas; address display names rarely contain bare commas in practice.
    return [parse_address(part) for part in raw.split(",") if part.strip()]


def parse_message(message: dict) -> ParsedEmail:
    """Parse a Gmail ``messages.get`` (format=full) response into a ParsedEmail."""
    payload = message.get("payload", {})
    headers = _headers_map(payload)

    occurred_at: datetime | None = None
    internal = message.get("internalDate")
    if internal:
        occurred_at = datetime.fromtimestamp(int(internal) / 1000, tz=timezone.utc)

    from_name, from_email = parse_address(headers.get("from", ""))

    return ParsedEmail(
        gmail_message_id=message["id"],
        gmail_thread_id=message.get("threadId"),
        history_id=str(message["historyId"]) if message.get("historyId") else None,
        subject=headers.get("subject"),
        occurred_at=occurred_at,
        from_name=from_name,
        from_email=from_email,
        to=_parse_address_list(headers.get("to", "")),
        cc=_parse_address_list(headers.get("cc", "")),
        snippet=message.get("snippet"),
        body_text=_extract_body_text(payload),
    )
