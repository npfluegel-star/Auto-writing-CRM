"""Unit tests for Recall/Svix webhook signature verification (no DB / no network)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import time

from app.integrations.recall import verify_svix_signature


def _sign(secret_b64: str, wid: str, ts: str, body: bytes) -> str:
    key = base64.b64decode(secret_b64)
    sig = base64.b64encode(hmac.new(key, f"{wid}.{ts}.".encode() + body, hashlib.sha256).digest()).decode()
    return f"v1,{sig}"


def _secret() -> tuple[str, str]:
    key_b64 = base64.b64encode(b"super-secret-key-bytes").decode()
    return f"whsec_{key_b64}", key_b64


def test_valid_signature_passes():
    secret, key_b64 = _secret()
    wid, ts, body = "msg_1", str(int(time.time())), b'{"event":"transcript.done"}'
    header = _sign(key_b64, wid, ts, body)
    assert verify_svix_signature(
        secret=secret, webhook_id=wid, webhook_timestamp=ts, signature_header=header, body=body
    )


def test_tampered_body_fails():
    secret, key_b64 = _secret()
    wid, ts, body = "msg_1", str(int(time.time())), b'{"event":"transcript.done"}'
    header = _sign(key_b64, wid, ts, body)
    assert not verify_svix_signature(
        secret=secret, webhook_id=wid, webhook_timestamp=ts, signature_header=header, body=b"tampered"
    )


def test_stale_timestamp_fails():
    secret, key_b64 = _secret()
    wid, ts, body = "msg_1", str(int(time.time()) - 9999), b"{}"
    header = _sign(key_b64, wid, ts, body)
    assert not verify_svix_signature(
        secret=secret, webhook_id=wid, webhook_timestamp=ts, signature_header=header, body=body
    )


def test_multiple_signatures_any_match_passes():
    secret, key_b64 = _secret()
    wid, ts, body = "msg_1", str(int(time.time())), b"{}"
    good = _sign(key_b64, wid, ts, body)
    header = f"v1,bogussig {good}"  # space-separated list; one valid entry
    assert verify_svix_signature(
        secret=secret, webhook_id=wid, webhook_timestamp=ts, signature_header=header, body=body
    )
