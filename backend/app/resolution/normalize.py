"""Normalization primitives for entity resolution.

Deterministic, dependency-light helpers used by every resolution path: canonicalize
email addresses (the strong anchor), extract and classify domains (free-mail domains
must never resolve to an organization), and normalize names for fuzzy comparison.
"""

from __future__ import annotations

import re

try:  # optional; improves name matching when present (added with the [resolution] extra)
    from unidecode import unidecode as _unidecode
except ImportError:  # pragma: no cover
    def _unidecode(s: str) -> str:
        return s

# Common consumer/free-mail domains. An email at one of these resolves a *person* but
# never an *organization* — the domain carries no org signal.
FREE_MAIL_DOMAINS: frozenset[str] = frozenset(
    {
        "gmail.com", "googlemail.com", "yahoo.com", "ymail.com", "hotmail.com",
        "outlook.com", "live.com", "msn.com", "icloud.com", "me.com", "mac.com",
        "aol.com", "proton.me", "protonmail.com", "pm.me", "gmx.com", "gmx.net",
        "mail.com", "zoho.com", "fastmail.com", "hey.com", "yandex.com",
    }
)

_NAME_FROM_EMAIL_RE = re.compile(r"^[\"']?(.*?)[\"']?\s*<.*>$")
_WS_RE = re.compile(r"\s+")


def normalize_email(email: str | None) -> str | None:
    """Lowercase, trim, and strip a ``+tag`` from the local part.

    Returns None for empty/invalid input. Dot-stripping (a Gmail-only quirk) is
    intentionally not applied — it would conflate addresses other providers treat as
    distinct identities.
    """
    if not email:
        return None
    email = email.strip().lower()
    if "@" not in email:
        return None
    local, _, domain = email.partition("@")
    local = local.split("+", 1)[0]
    if not local or not domain:
        return None
    return f"{local}@{domain}"


def extract_domain(email: str | None) -> str | None:
    norm = normalize_email(email)
    if not norm:
        return None
    return norm.partition("@")[2] or None


def is_free_mail(domain: str | None) -> bool:
    return bool(domain) and domain.lower() in FREE_MAIL_DOMAINS


def normalize_name(name: str | None) -> str | None:
    """Casefold, transliterate to ASCII, and collapse whitespace for comparison."""
    if not name:
        return None
    name = _unidecode(name).strip()
    name = _WS_RE.sub(" ", name)
    return name.casefold() or None


def parse_address(raw: str) -> tuple[str | None, str | None]:
    """Split a header address like ``"Jane Doe" <jane@acme.com>`` into (name, email).

    Falls back gracefully for bare addresses or display-name-only values.
    """
    if not raw:
        return None, None
    raw = raw.strip()
    name: str | None = None
    email: str | None = None

    if "<" in raw and ">" in raw:
        m = _NAME_FROM_EMAIL_RE.match(raw)
        if m:
            name = m.group(1).strip().strip('"').strip("'") or None
        inner = raw[raw.find("<") + 1 : raw.find(">")].strip()
        email = normalize_email(inner)
    elif "@" in raw:
        email = normalize_email(raw)
    else:
        name = raw or None

    return name, email
