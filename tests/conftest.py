"""
Shared test helpers. Chain and CircuitBreaker both accept an injectable
clock/sleep function specifically so timing-dependent behavior (backoff,
circuit-breaker cooldowns) can be tested deterministically and fast, without
real sleeping and without mocking the logic under test itself — only the
passage of time is faked.
"""
import pytest


class FakeClock:
    """A controllable stand-in for time.monotonic()."""

    def __init__(self, start: float = 0.0):
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class RecordingSleep:
    """A stand-in for time.sleep() that records durations instead of
    actually waiting, and can drive a FakeClock forward to match."""

    def __init__(self, clock: FakeClock = None):
        self.calls = []
        self._clock = clock

    def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)
        if self._clock is not None:
            self._clock.advance(seconds)


class Flaky:
    """A callable that raises `exc` on its first `fail_times` calls, then
    returns `result` on every call after that. `.calls` tracks exactly how
    many times it was invoked, for asserting retry/breaker behavior."""

    def __init__(self, fail_times: int, result="ok", exc=RuntimeError("boom")):
        self.fail_times = fail_times
        self.result = result
        self.exc = exc
        self.calls = 0

    def __call__(self, *args, **kwargs):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise self.exc
        return self.result


def make_flaky(fail_times: int, result="ok", exc=RuntimeError("boom")):
    return Flaky(fail_times, result=result, exc=exc)


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def recording_sleep(clock):
    return RecordingSleep(clock)
