"""Probabilistic match scoring — an in-house Fellegi-Sunter model.

This is the same math Splink implements: each comparison feature is assigned, per
agreement level, an ``m`` (P(level | the pair is a true match)) and a ``u``
(P(level | not a match)); the per-feature match weight is ``log2(m/u)``; the total is
the prior weight plus the feature weights; and the match probability is the logistic of
the total. Term-frequency adjustment raises ``u`` for common names so that agreeing on
"John Smith" counts for far less than agreeing on a rare name.

Done in-house (vs. Splink) because resolution here is *incremental* — one record scored
against a small blocked candidate set — rather than a batch dedup. Splink remains the
right tool for periodic offline whole-dataset dedup.

Pure functions: no DB, no I/O. Fully unit-testable.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from rapidfuzz.distance import JaroWinkler

from app.resolution.normalize import normalize_name

# Prior that a *blocked* candidate pair is a true match. Deliberately low so that a name
# agreement *alone* lands in the confirm band, never auto-merge — auto-merge requires a
# corroborating signal (same domain/org/similar email). This is the anti-over-merge knob.
PRIOR_MATCH = 0.008

# (m, u) per feature/level. Weight = log2(m/u): >0 supports a match, <0 argues against.
_NAME = {
    "exact": (0.94, 0.001),   # u overridden by term-frequency adjustment
    "similar": (0.30, 0.02),
    "different": (0.04, 0.78),
}
_DOMAIN = {"same": (0.55, 0.03), "different": (0.30, 0.55)}
_ORG = {"same": (0.60, 0.04), "different": (0.25, 0.55)}
_EMAIL_LOCAL = {"similar": (0.50, 0.05)}  # only a positive signal; never penalizes


@dataclass
class Candidate:
    """The features of one person used for scoring."""

    person_id: object
    name: str | None  # raw display name
    domain: str | None  # primary-email domain, already free-mail-filtered (None if free/absent)
    org_id: object | None = None
    email_local: str | None = None  # local part of primary email
    extra: dict = field(default_factory=dict)


def _weight(m: float, u: float) -> float:
    return math.log2(m / u)


def _name_level(a: str | None, b: str | None) -> tuple[str | None, float]:
    na, nb = normalize_name(a), normalize_name(b)
    if not na or not nb:
        return None, 0.0
    jw = JaroWinkler.similarity(na, nb)
    if jw >= 0.92:
        return "exact", jw
    if jw >= 0.80:
        return "similar", jw
    return "different", jw


def score_pair(a: Candidate, b: Candidate, *, name_u_exact: float = 0.001) -> tuple[float, dict]:
    """Return (match_probability, signals) for a candidate pair.

    ``name_u_exact`` is the term-frequency-adjusted u for an exact name agreement: pass a
    larger value for common names (e.g. the in-workspace frequency of that name) to
    down-weight the agreement.
    """
    total = _weight(PRIOR_MATCH, 1 - PRIOR_MATCH)
    signals: dict = {"prior_weight": round(total, 3), "features": {}}

    # Name (with TF adjustment on the exact level).
    level, jw = _name_level(a.name, b.name)
    if level is not None:
        m, u = _NAME[level]
        if level == "exact":
            u = max(u, name_u_exact)
        w = _weight(m, u)
        total += w
        signals["features"]["name"] = {"level": level, "jw": round(jw, 3), "weight": round(w, 3)}

    # Email domain.
    if a.domain and b.domain:
        level = "same" if a.domain == b.domain else "different"
        m, u = _DOMAIN[level]
        w = _weight(m, u)
        total += w
        signals["features"]["domain"] = {"level": level, "weight": round(w, 3)}

    # Organization.
    if a.org_id and b.org_id:
        level = "same" if a.org_id == b.org_id else "different"
        m, u = _ORG[level]
        w = _weight(m, u)
        total += w
        signals["features"]["org"] = {"level": level, "weight": round(w, 3)}

    # Email local-part similarity (positive-only).
    if a.email_local and b.email_local:
        if JaroWinkler.similarity(a.email_local, b.email_local) >= 0.90:
            m, u = _EMAIL_LOCAL["similar"]
            w = _weight(m, u)
            total += w
            signals["features"]["email_local"] = {"level": "similar", "weight": round(w, 3)}

    probability = (2.0 ** total) / (1.0 + 2.0 ** total)
    signals["total_weight"] = round(total, 3)
    signals["probability"] = round(probability, 4)
    return probability, signals
