import time

import pytest

from relay import AllTiersFailed, Chain, Tier
from conftest import make_flaky


def _chain(tiers, clock=None, sleep=None, **kwargs):
    if clock is not None:
        kwargs["clock"] = clock
    if sleep is not None:
        kwargs["sleep_fn"] = sleep
    return Chain(tiers, **kwargs)


class TestBasicFallback:
    def test_first_tier_success_short_circuits(self):
        second = make_flaky(0, result="second")
        chain = Chain([
            Tier("first", lambda: "first"),
            Tier("second", second),
        ])

        result = chain.run()

        assert result.value == "first"
        assert result.tier == "first"
        assert second.calls == 0, "a later tier must not be called when an earlier one succeeds"
        assert len(result.attempts) == 1

    def test_falls_through_to_second_tier_on_exception(self):
        chain = Chain([
            Tier("broken", make_flaky(999)),
            Tier("working", lambda: "rescued"),
        ])

        result = chain.run()

        assert result.value == "rescued"
        assert result.tier == "working"
        assert [a.tier for a in result.attempts] == ["broken", "working"]
        assert result.attempts[0].succeeded is False
        assert "boom" in result.attempts[0].error

    def test_all_tiers_failing_raises_with_full_history(self):
        chain = Chain([
            Tier("a", make_flaky(999, exc=ValueError("a died"))),
            Tier("b", make_flaky(999, exc=RuntimeError("b died"))),
        ])

        with pytest.raises(AllTiersFailed) as excinfo:
            chain.run()

        attempts = excinfo.value.attempts
        assert [a.tier for a in attempts] == ["a", "b"]
        assert "a died" in attempts[0].error
        assert "b died" in attempts[1].error
        assert "a died" in str(excinfo.value) and "b died" in str(excinfo.value)

    def test_arguments_are_passed_through_to_tier_fn(self):
        chain = Chain([Tier("echo", lambda x, sep=", ": f"{x}{sep}done")])

        assert chain.run("task").value == "task, done"
        assert chain.run("task", sep="|").value == "task|done"

    def test_empty_chain_is_rejected_at_construction(self):
        with pytest.raises(ValueError):
            Chain([])

    def test_duplicate_tier_names_are_rejected_at_construction(self):
        with pytest.raises(ValueError):
            Chain([Tier("same", lambda: 1), Tier("same", lambda: 2)])


class TestFailurePredicate:
    def test_disguised_failure_falls_through(self):
        # An HTTP 200 that says "rate limited" or an empty model response
        # is still a failure — is_failure() catches what exceptions can't.
        chain = Chain([
            Tier("lying-api", lambda: "", is_failure=lambda v: v == ""),
            Tier("honest-api", lambda: "real answer"),
        ])

        result = chain.run()

        assert result.value == "real answer"
        assert result.attempts[0].error == "rejected by is_failure"

    def test_passing_value_is_not_rejected(self):
        chain = Chain([
            Tier("api", lambda: "fine", is_failure=lambda v: v == ""),
        ])
        assert chain.run().value == "fine"


class TestRetries:
    def test_tier_retries_before_falling_through(self, clock, recording_sleep):
        fn = make_flaky(2, result="eventually")  # fails twice, then works
        chain = _chain(
            [Tier("flaky", fn, retries=2, backoff=1.5)],
            clock=clock, sleep=recording_sleep,
        )

        result = chain.run()

        assert result.value == "eventually"
        assert fn.calls == 3
        assert recording_sleep.calls == [1.5, 1.5]

    def test_retries_exhausted_falls_to_next_tier(self, clock, recording_sleep):
        fn = make_flaky(999)
        chain = _chain(
            [Tier("flaky", fn, retries=2), Tier("backup", lambda: "saved")],
            clock=clock, sleep=recording_sleep,
        )

        result = chain.run()

        assert result.value == "saved"
        assert fn.calls == 3, "retries=2 means 3 total calls"
        # One Attempt per tier, not per retry — retries are internal.
        assert [a.tier for a in result.attempts] == ["flaky", "backup"]

    def test_no_backoff_sleep_when_backoff_is_zero(self, clock, recording_sleep):
        chain = _chain(
            [Tier("flaky", make_flaky(1), retries=1)],
            clock=clock, sleep=recording_sleep,
        )
        chain.run()
        assert recording_sleep.calls == []


class TestCircuitBreaker:
    def _breaker_chain(self, clock, fn, threshold=2, cooldown=30.0, backup=None):
        tiers = [Tier("guarded", fn, breaker_threshold=threshold,
                      breaker_cooldown=cooldown)]
        if backup is not None:
            tiers.append(Tier("backup", backup))
        return _chain(tiers, clock=clock)

    def test_breaker_opens_after_threshold_and_skips_tier(self, clock):
        fn = make_flaky(999)
        chain = self._breaker_chain(clock, fn, threshold=2, backup=lambda: "b")

        chain.run()  # failure 1
        chain.run()  # failure 2 -> breaker opens
        result = chain.run()  # tier should now be skipped entirely

        assert fn.calls == 2, "an open breaker must not invoke the tier at all"
        assert result.attempts[0].error == "circuit open"
        assert result.value == "b"

    def test_breaker_allows_trial_call_after_cooldown(self, clock):
        fn = make_flaky(2, result="recovered")
        chain = self._breaker_chain(clock, fn, threshold=2, cooldown=30.0,
                                    backup=lambda: "b")

        chain.run()  # failure 1
        chain.run()  # failure 2 -> opens
        clock.advance(31)
        result = chain.run()  # half-open trial call goes through

        assert fn.calls == 3
        assert result.value == "recovered"
        assert result.tier == "guarded"

    def test_failed_trial_call_reopens_for_another_full_cooldown(self, clock):
        fn = make_flaky(999)
        chain = self._breaker_chain(clock, fn, threshold=1, cooldown=30.0,
                                    backup=lambda: "b")

        chain.run()          # failure -> opens
        clock.advance(31)
        chain.run()          # trial call fails -> reopens
        clock.advance(15)    # NOT past the new cooldown
        chain.run()

        assert fn.calls == 2, "the failed trial must restart the cooldown window"

    def test_reset_clears_breaker_state(self, clock):
        fn = make_flaky(999)
        chain = self._breaker_chain(clock, fn, threshold=1, backup=lambda: "b")

        chain.run()   # opens the breaker
        chain.reset()
        chain.run()   # breaker closed again -> tier is called

        assert fn.calls == 2


class TestTimeout:
    def test_slow_tier_times_out_and_falls_through(self):
        def slow():
            time.sleep(5)
            return "too late"

        chain = Chain([
            Tier("slow", slow, timeout=0.2),
            Tier("fast", lambda: "quick"),
        ])

        start = time.monotonic()
        result = chain.run()
        elapsed = time.monotonic() - start

        assert result.value == "quick"
        assert "timeout" in result.attempts[0].error.lower()
        assert elapsed < 2, "must not wait for the slow call to actually finish"

    def test_fast_tier_within_timeout_succeeds(self):
        chain = Chain([Tier("ok", lambda: "v", timeout=5.0)])
        assert chain.run().value == "v"

    def test_exception_inside_timed_tier_is_reported_not_swallowed(self):
        def dies():
            raise KeyError("inner failure")

        chain = Chain([
            Tier("dies", dies, timeout=5.0),
            Tier("backup", lambda: "b"),
        ])

        result = chain.run()

        assert result.value == "b"
        assert "inner failure" in result.attempts[0].error


class TestObservability:
    def test_on_attempt_hook_sees_every_attempt_in_order(self):
        seen = []
        chain = Chain(
            [Tier("bad", make_flaky(999)), Tier("good", lambda: "v")],
            on_attempt=seen.append,
        )

        chain.run()

        assert [(a.tier, a.succeeded) for a in seen] == [("bad", False), ("good", True)]

    def test_on_attempt_hook_also_sees_circuit_open_skips(self, clock):
        seen = []
        chain = _chain(
            [
                Tier("guarded", make_flaky(999), breaker_threshold=1),
                Tier("backup", lambda: "b"),
            ],
            clock=clock,
            on_attempt=seen.append,
        )

        chain.run()  # failure -> breaker opens
        chain.run()  # guarded is skipped this time

        skipped = [a for a in seen if a.error == "circuit open"]
        assert len(skipped) == 1, "a breaker skip must still be visible to observability"
        assert skipped[0].tier == "guarded"

    def test_total_latency_is_sum_of_attempts(self, clock):
        def one_tick():
            clock.advance(0.010)
            return "v"

        def failing_tick():
            clock.advance(0.005)
            raise RuntimeError("no")

        chain = _chain(
            [Tier("f", failing_tick), Tier("s", one_tick)], clock=clock
        )
        result = chain.run()

        assert result.total_latency_ms == pytest.approx(15.0)
