"""
relay.core — a generic multi-tier fallback executor.

Chain.run() tries each Tier in order and returns the first success. This is
the same shape as any real fallback stack: a fast/free/local option first, a
cheaper API next, an expensive one last, a fixed "always works" option at
the very end — try the cheap thing, and only pay for the expensive thing
when you actually have to.

A "success" isn't just "didn't raise" — an API can return HTTP 200 with a
body that says "rate limited" or a model can return an empty string. Each
Tier can supply `is_failure(value) -> bool` to catch that case too, so a
disguised failure still falls through to the next tier instead of being
returned as if it worked.
"""
from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from .breaker import CircuitBreaker
from .errors import AllTiersFailed


@dataclass(frozen=True)
class Attempt:
    """A record of one call to one tier (a tier with retries produces one
    Attempt per Chain.run() call, summarizing its own internal retries —
    not one Attempt per retry)."""
    tier: str
    succeeded: bool
    error: Optional[str]
    latency_ms: float


@dataclass(frozen=True)
class RelayResult:
    value: Any
    tier: str
    attempts: List[Attempt]

    @property
    def total_latency_ms(self) -> float:
        return sum(a.latency_ms for a in self.attempts)


class Tier:
    """One rung of the fallback chain.

    `fn` is any callable — a model call, an HTTP request, a subprocess
    wrapper, whatever the risky/costly/rate-limited operation actually is.
    Chain.run(*args, **kwargs) calls it as `fn(*args, **kwargs)`.
    """

    def __init__(
        self,
        name: str,
        fn: Callable[..., Any],
        *,
        retries: int = 0,
        backoff: float = 0.0,
        timeout: Optional[float] = None,
        is_failure: Optional[Callable[[Any], bool]] = None,
        breaker_threshold: Optional[int] = None,
        breaker_cooldown: float = 30.0,
    ):
        self.name = name
        self.fn = fn
        self.retries = retries
        self.backoff = backoff
        self.timeout = timeout
        self.is_failure = is_failure
        self.breaker_threshold = breaker_threshold
        self.breaker_cooldown = breaker_cooldown


class Chain:
    """
    Example:
        chain = Chain([
            Tier("local", call_local_model, timeout=2.0),
            Tier("cheap-api", call_cheap_api, retries=1, breaker_threshold=5),
            Tier("premium-api", call_premium_api),
        ])
        result = chain.run(prompt)
        print(result.value, "came from", result.tier)
    """

    def __init__(
        self,
        tiers: List[Tier],
        *,
        on_attempt: Optional[Callable[[Attempt], None]] = None,
        clock: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ):
        if not tiers:
            raise ValueError("Chain needs at least one tier")
        names = [t.name for t in tiers]
        if len(names) != len(set(names)):
            raise ValueError(f"tier names must be unique, got: {names}")

        self.tiers = tiers
        self.on_attempt = on_attempt
        self._clock = clock
        self._sleep = sleep_fn
        self._breakers: Dict[str, CircuitBreaker] = {
            t.name: CircuitBreaker(t.breaker_threshold, t.breaker_cooldown)
            for t in tiers
            if t.breaker_threshold is not None
        }

    def run(self, *args: Any, **kwargs: Any) -> RelayResult:
        """Try each tier in order; return the first success. Raises
        AllTiersFailed (carrying every attempt made) if none succeed."""
        attempts: List[Attempt] = []

        for tier in self.tiers:
            breaker = self._breakers.get(tier.name)
            if breaker is not None and not breaker.allow(self._clock()):
                skipped = Attempt(tier.name, False, "circuit open", 0.0)
                attempts.append(skipped)
                if self.on_attempt is not None:
                    self.on_attempt(skipped)
                continue

            value, attempt = self._call_tier(tier, args, kwargs)
            attempts.append(attempt)
            if self.on_attempt is not None:
                self.on_attempt(attempt)
            if attempt.succeeded:
                return RelayResult(value=value, tier=tier.name, attempts=attempts)

        raise AllTiersFailed(attempts)

    def reset(self) -> None:
        """Clear all circuit-breaker state, as if the Chain were freshly
        constructed. Mainly useful in long-lived processes/tests."""
        for breaker in self._breakers.values():
            breaker.record_success()

    def _call_tier(self, tier: Tier, args: tuple, kwargs: dict) -> tuple:
        breaker = self._breakers.get(tier.name)
        error: Optional[str] = None
        elapsed_ms = 0.0

        for attempt_num in range(tier.retries + 1):
            start = self._clock()
            succeeded, value, error = self._try_once(tier, args, kwargs)
            elapsed_ms = (self._clock() - start) * 1000

            if breaker is not None:
                if succeeded:
                    breaker.record_success()
                else:
                    breaker.record_failure(self._clock())

            if succeeded:
                return value, Attempt(tier.name, True, None, elapsed_ms)

            if attempt_num < tier.retries:
                if tier.backoff:
                    self._sleep(tier.backoff)
                continue

        return None, Attempt(tier.name, False, error, elapsed_ms)

    def _try_once(self, tier: Tier, args: tuple, kwargs: dict) -> tuple:
        """One raw call to `tier.fn`. Returns (succeeded, value, error)."""
        try:
            value = self._invoke(tier, args, kwargs)
        except Exception as exc:
            return False, None, f"{type(exc).__name__}: {exc}"
        if tier.is_failure is not None and tier.is_failure(value):
            return False, None, "rejected by is_failure"
        return True, value, None

    def _invoke(self, tier: Tier, args: tuple, kwargs: dict) -> Any:
        if tier.timeout is None:
            return tier.fn(*args, **kwargs)

        # A plain Python callable can't be forcibly cancelled — there's no
        # safe way to kill a thread mid-call. This runs it on a daemon
        # thread and stops WAITING on it after `timeout` seconds; the call
        # itself keeps running in the background until it finishes (or
        # forever, if it never does). That's a real limitation, not a bug —
        # see the README.
        result_queue: "queue.Queue" = queue.Queue(maxsize=1)

        def _target() -> None:
            try:
                result_queue.put(("ok", tier.fn(*args, **kwargs)))
            except Exception as exc:  # noqa: BLE001 - relayed to the caller's thread
                result_queue.put(("error", exc))

        thread = threading.Thread(target=_target, daemon=True)
        thread.start()
        try:
            kind, payload = result_queue.get(timeout=tier.timeout)
        except queue.Empty:
            raise TimeoutError(
                f"tier '{tier.name}' exceeded its {tier.timeout}s timeout"
            )
        if kind == "error":
            raise payload
        return payload
