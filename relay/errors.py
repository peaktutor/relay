"""relay.errors — exceptions raised by a Chain."""
from __future__ import annotations

from typing import TYPE_CHECKING, List

if TYPE_CHECKING:
    from .core import Attempt


class AllTiersFailed(Exception):
    """Every tier in the chain failed. `.attempts` has one entry per tier
    that was actually tried, in order, with the reason each one failed."""

    def __init__(self, attempts: "List[Attempt]"):
        self.attempts = attempts
        summary = "; ".join(f"{a.tier}: {a.error}" for a in attempts)
        super().__init__(f"every tier failed: {summary}")
