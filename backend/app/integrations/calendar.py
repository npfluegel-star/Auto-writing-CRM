"""Google Calendar REST client + event parsing.

A thin async wrapper over the Calendar API using the stored OAuth access token. Covers
the two sync paths (full pagination bounded by ``timeMin`` and incremental via
``syncToken``), the ``events.watch``/``channels.stop`` push calls, and pure parsing of
an event into the attendee list — the bridge that lets Phase 4 transcript speakers
resolve to real people.

Parsing helpers are pure functions (no I/O) so they are unit-testable without network.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, time, timezone

import httpx

API_BASE = "https://www.googleapis.com/calendar/v3"


class SyncTokenExpired(Exception):
    """Raised when ``events.list`` returns 410 — the syncToken is stale and the caller
    must perform a full re-sync to obtain a fresh token."""


@dataclass
class ParsedEventPerson:
    name: str | None
    email: str | None


@dataclass
class ParsedCalendarEvent:
    gcal_event_id: str
    status: str | None
    summary: str | None
    description: str | None
    occurred_at: datetime | None
    organizer: ParsedEventPerson | None
    attendees: list[ParsedEventPerson] = field(default_factory=list)

    @property
    def is_cancelled(self) -> bool:
        return self.status == "cancelled"


class CalendarClient:
    def __init__(self, access_token: str):
        self._headers = {"Authorization": f"Bearer {access_token}"}

    async def list_events(
        self,
        *,
        calendar_id: str = "primary",
        sync_token: str | None = None,
        page_token: str | None = None,
        time_min: datetime | None = None,
    ) -> dict:
        """One page of ``events.list``. Raises :class:`SyncTokenExpired` on HTTP 410."""
        params: dict = {"singleEvents": "true", "showDeleted": "true", "maxResults": 250}
        if sync_token:
            params["syncToken"] = sync_token
        else:
            # timeMin/orderBy are only valid on a full sync (no syncToken).
            if time_min is not None:
                params["timeMin"] = time_min.astimezone(timezone.utc).isoformat()
            params["orderBy"] = "updated"
        if page_token:
            params["pageToken"] = page_token

        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.get(
                f"{API_BASE}/calendars/{calendar_id}/events", headers=self._headers, params=params
            )
            if r.status_code == 410:
                raise SyncTokenExpired(sync_token or "")
            r.raise_for_status()
            return r.json()

    async def watch(self, *, calendar_id: str, address: str, token: str, ttl_seconds: int | None = None) -> dict:
        body: dict = {"id": str(uuid.uuid4()), "type": "web_hook", "address": address, "token": token}
        if ttl_seconds:
            body["params"] = {"ttl": str(ttl_seconds)}
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(
                f"{API_BASE}/calendars/{calendar_id}/events/watch", headers=self._headers, json=body
            )
            r.raise_for_status()
            return r.json()

    async def stop_channel(self, *, channel_id: str, resource_id: str) -> None:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(
                f"{API_BASE}/channels/stop", headers=self._headers,
                json={"id": channel_id, "resourceId": resource_id},
            )
            # 404 == already gone; treat as success.
            if r.status_code not in (200, 204, 404):
                r.raise_for_status()


# --------------------------------------------------------------------------- #
# Pure parsing helpers
# --------------------------------------------------------------------------- #
def _parse_when(when: dict | None) -> datetime | None:
    """Parse an event start/end block (``dateTime`` timed or ``date`` all-day)."""
    if not when:
        return None
    if when.get("dateTime"):
        raw = when["dateTime"].replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    if when.get("date"):
        try:
            d = datetime.fromisoformat(when["date"]).date()
        except ValueError:
            return None
        return datetime.combine(d, time.min, tzinfo=timezone.utc)
    return None


def _person(d: dict | None) -> ParsedEventPerson | None:
    if not d or not (d.get("email") or d.get("displayName")):
        return None
    return ParsedEventPerson(name=d.get("displayName"), email=d.get("email"))


def parse_event(event: dict) -> ParsedCalendarEvent:
    """Parse a Calendar ``events`` resource into a ParsedCalendarEvent.

    Resource attendees (meeting rooms, ``resource: true``) are excluded — only real
    people become the candidate set for transcript-speaker resolution.
    """
    attendees: list[ParsedEventPerson] = []
    for a in event.get("attendees", []) or []:
        if a.get("resource"):
            continue
        p = _person(a)
        if p:
            attendees.append(p)

    return ParsedCalendarEvent(
        gcal_event_id=event["id"],
        status=event.get("status"),
        summary=event.get("summary"),
        description=event.get("description"),
        occurred_at=_parse_when(event.get("start")),
        organizer=_person(event.get("organizer")),
        attendees=attendees,
    )
