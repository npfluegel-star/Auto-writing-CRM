"""Recall.ai integration: webhook signature verification, API client, transcript parsing.

Recall delivers recording/transcript webhooks via Svix (``webhook-id`` /
``webhook-timestamp`` / ``webhook-signature`` headers). The signature check and the
transcript parser are pure functions so they are unit-testable without network. The
API client is a thin async wrapper used by the ingest/purge jobs.

Privacy posture (Granola): keep the transcript, delete the audio once transcription is
confirmed complete — never store audio long-term. The delete call lives in the gated
``recall.purge_audio`` job, not here.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
from dataclasses import dataclass, field

import httpx

# Desktop SDK / recording lifecycle event names we act on.
EVENT_UPLOAD_COMPLETE = "sdk_upload.complete"
EVENT_TRANSCRIPT_DONE = "transcript.done"
EVENT_TRANSCRIPT_FAILED = "transcript.failed"

_SIGNATURE_TOLERANCE_SECONDS = 5 * 60


def verify_svix_signature(
    *, secret: str, webhook_id: str, webhook_timestamp: str, signature_header: str, body: bytes
) -> bool:
    """Verify a Svix-signed webhook (the scheme Recall uses).

    ``secret`` is the dashboard signing secret (``whsec_<base64>``). The signed content
    is ``{id}.{timestamp}.{body}``; the expected signature is the base64 HMAC-SHA256.
    The ``webhook-signature`` header is a space-separated list of ``v1,<sig>`` entries
    (supporting key rotation); a match on any entry passes. Stale timestamps are
    rejected to blunt replay.
    """
    if not secret or not webhook_id or not webhook_timestamp or not signature_header:
        return False

    try:
        if abs(time.time() - int(webhook_timestamp)) > _SIGNATURE_TOLERANCE_SECONDS:
            return False
    except ValueError:
        return False

    key = base64.b64decode(secret.split("_", 1)[1] if secret.startswith("whsec_") else secret)
    signed = f"{webhook_id}.{webhook_timestamp}.".encode() + body
    expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()

    for part in signature_header.split():
        _, _, sig = part.partition(",")
        if sig and hmac.compare_digest(sig, expected):
            return True
    return False


@dataclass
class TranscriptSpeaker:
    name: str | None
    email: str | None


@dataclass
class ParsedTranscript:
    speakers: list[TranscriptSpeaker] = field(default_factory=list)
    text: str = ""


def parse_transcript(transcript: dict | list | None, participants: list | None = None) -> ParsedTranscript:
    """Extract distinct speakers and a flat text body from a Recall transcript.

    Defensive against shape drift: handles a list of segments or an object with a
    ``segments``/``transcript`` array, and pulls speaker name/email from the segment or
    from the recording's participant list. Speakers carry an email only when Recall
    supplies one (the bridge that lets a speaker resolve deterministically).
    """
    # Build a name -> email map from the participant list when available.
    email_by_name: dict[str, str] = {}
    for p in participants or []:
        if isinstance(p, dict):
            name = (p.get("name") or "").strip().casefold()
            email = p.get("email") or p.get("email_address")
            if name and email:
                email_by_name[name] = email

    segments = transcript
    if isinstance(transcript, dict):
        segments = transcript.get("segments") or transcript.get("transcript") or []
    if not isinstance(segments, list):
        segments = []

    seen: dict[tuple[str | None, str | None], TranscriptSpeaker] = {}
    parts: list[str] = []
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        name = seg.get("speaker") or seg.get("speaker_name") or (seg.get("participant") or {}).get("name")
        email = seg.get("speaker_email") or (seg.get("participant") or {}).get("email")
        if not email and name:
            email = email_by_name.get(name.strip().casefold())
        text = seg.get("text")
        if not text and isinstance(seg.get("words"), list):
            text = " ".join(w.get("text", "") for w in seg["words"] if isinstance(w, dict))
        if text:
            parts.append(f"{name}: {text}" if name else text)
        key = (name, email)
        if (name or email) and key not in seen:
            seen[key] = TranscriptSpeaker(name=name, email=email)

    return ParsedTranscript(speakers=list(seen.values()), text="\n".join(parts))


class RecallClient:
    """Thin async client over the Recall API. Exact response shapes can vary by API
    version/region; callers read fields defensively."""

    def __init__(self, api_key: str, base_url: str):
        self._headers = {"Authorization": f"Token {api_key}"}
        self._base = base_url.rstrip("/")

    async def get_recording(self, recording_id: str) -> dict:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.get(f"{self._base}/api/v1/recording/{recording_id}/", headers=self._headers)
            r.raise_for_status()
            return r.json()

    async def get_transcript(self, transcript_id: str) -> dict:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.get(f"{self._base}/api/v1/transcript/{transcript_id}/", headers=self._headers)
            r.raise_for_status()
            return r.json()

    async def download_json(self, url: str) -> dict | list:
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.get(url)
            r.raise_for_status()
            return r.json()

    async def delete_recording(self, recording_id: str) -> None:
        """Purge the recording media (audio/video). Idempotent: a 404 is fine."""
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.delete(f"{self._base}/api/v1/recording/{recording_id}/", headers=self._headers)
            if r.status_code not in (200, 202, 204, 404):
                r.raise_for_status()
