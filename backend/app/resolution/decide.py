"""Three-tier decision over a match probability.

- ``>= AUTO``    → auto-link / auto-merge (high confidence).
- ``CONFIRM..AUTO`` → human-confirm queue (a merge candidate).
- ``< CONFIRM``  → treat as not-a-match (resolve to a new entity, or leave unresolved).

Thresholds are deliberately conservative toward the confirm queue: never auto-merge
below ``AUTO``, and never silently merge a mid-confidence pair.
"""

from __future__ import annotations

from typing import Literal

AUTO_THRESHOLD = 0.92
CONFIRM_THRESHOLD = 0.55

Decision = Literal["auto", "confirm", "new"]


def classify(probability: float) -> Decision:
    if probability >= AUTO_THRESHOLD:
        return "auto"
    if probability >= CONFIRM_THRESHOLD:
        return "confirm"
    return "new"
