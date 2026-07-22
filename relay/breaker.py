"""
relay.breaker — per-tier circuit breaker.

A tier that's chronically failing (an API that's down, a model that's out of
quota) shouldn't be retried on every single call — that just adds latency to
every request while it waits to fail again. After `threshold` consecutive
failures the breaker "opens" and the tier is skipped outright for
`cooldown` seconds. Once the cooldown elapses, exactly one "trial" call is
allowed through (half-open) to test whether the tier has recovered; that
trial either closes the breaker (success) or reopens it for another full
cooldown (failure).
"""
from __future__ import annotations

from typing import Optional


class CircuitBreaker:
    def __init__(self, threshold: int, cooldown: float):
        if threshold < 1:
            raise ValueError("threshold must be at least 1")
        self.threshold = threshold
        self.cooldown = cooldown
        self._consecutive_failures = 0
        self._opened_at: Optional[float] = None

    def allow(self, now: float) -> bool:
        """Whether a call should be permitted through right now."""
        if self._opened_at is None:
            return True
        return (now - self._opened_at) >= self.cooldown

    def record_success(self) -> None:
        self._consecutive_failures = 0
        self._opened_at = None

    def record_failure(self, now: float) -> None:
        self._consecutive_failures += 1
        if self._consecutive_failures >= self.threshold:
            # Reopens the cooldown window on every failure once open,
            # including a failed half-open trial call.
            self._opened_at = now

    @property
    def is_open(self) -> bool:
        return self._opened_at is not None
