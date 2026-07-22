import pytest

from relay.breaker import CircuitBreaker


class TestCircuitBreakerUnit:
    def test_starts_closed(self):
        b = CircuitBreaker(threshold=3, cooldown=30)
        assert b.allow(now=0.0)
        assert not b.is_open

    def test_opens_only_at_threshold(self):
        b = CircuitBreaker(threshold=3, cooldown=30)
        b.record_failure(now=1.0)
        b.record_failure(now=2.0)
        assert not b.is_open, "below threshold must stay closed"
        b.record_failure(now=3.0)
        assert b.is_open
        assert not b.allow(now=4.0)

    def test_success_resets_the_failure_streak(self):
        b = CircuitBreaker(threshold=2, cooldown=30)
        b.record_failure(now=1.0)
        b.record_success()
        b.record_failure(now=2.0)
        assert not b.is_open, "non-consecutive failures must not open the breaker"

    def test_allows_again_after_cooldown(self):
        b = CircuitBreaker(threshold=1, cooldown=30)
        b.record_failure(now=0.0)
        assert not b.allow(now=29.9)
        assert b.allow(now=30.0)

    def test_success_after_cooldown_closes_fully(self):
        b = CircuitBreaker(threshold=1, cooldown=30)
        b.record_failure(now=0.0)
        b.record_success()
        assert not b.is_open
        assert b.allow(now=0.1)

    def test_zero_threshold_is_rejected(self):
        with pytest.raises(ValueError):
            CircuitBreaker(threshold=0, cooldown=30)
