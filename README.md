# Relay

A multi-tier fallback executor for Python. Define an ordered chain of ways
to get the same job done — a free local model, a cheap API, an expensive
API, a canned response — and Relay tries them in order, returning the first
success. The expensive option only runs when the cheap ones actually failed.

```python
from relay import Chain, Tier

chain = Chain([
    Tier("local",   call_local_model, timeout=2.0),
    Tier("cheap",   call_cheap_api,   retries=1, breaker_threshold=5),
    Tier("premium", call_premium_api),
])

result = chain.run(prompt)
print(result.value, "— served by", result.tier)
```

This is the pattern behind any system that has to stay up when its
dependencies don't: an AI assistant that degrades from a local model to a
paid API instead of going silent, a data pipeline with a mirror for its
primary source, a notification sender with SMS fallback for email. Relay is
that pattern extracted into one small, dependency-free library instead of
being re-implemented as ad-hoc try/excepts around every call site.

## What each tier can do

| Option | What it does |
|---|---|
| `retries` / `backoff` | Retry this tier N extra times before falling through, sleeping `backoff` seconds between tries. |
| `timeout` | Stop waiting on this tier after N seconds and fall through (see caveat below). |
| `is_failure` | Catch *disguised* failures — an HTTP 200 that says "rate limited", an empty model response. If `is_failure(value)` is true, the value is treated as a failure and the chain falls through. |
| `breaker_threshold` / `breaker_cooldown` | Circuit breaker: after N consecutive failures the tier is skipped entirely for `cooldown` seconds, instead of adding its failure latency to every single request. One trial call is let through after the cooldown; success closes the breaker, failure restarts the cooldown. |

## Results and observability

`chain.run()` returns a `RelayResult`:

```python
result.value             # what the winning tier returned
result.tier              # which tier won
result.attempts          # one Attempt per tier tried: (tier, succeeded, error, latency_ms)
result.total_latency_ms  # end-to-end cost of the whole run
```

If every tier fails, `run()` raises `AllTiersFailed` — and the exception
carries the full attempt history, so the error you log tells you *why each
tier failed*, not just that everything did.

For live monitoring, pass `on_attempt=` to the `Chain` — it's called with
every attempt as it happens, including circuit-breaker skips, so a metrics
counter or log line sees exactly what the chain did.

## Design notes

- **Failure ≠ exception.** Real dependencies fail politely: HTTP 200 with an
  error body, an empty string from an overloaded model. `is_failure` exists
  because "didn't raise" is not the same as "worked".
- **Retries are per-tier, attempts are per-run.** A tier with `retries=2`
  produces one `Attempt` summarizing its 3 calls — the attempt history tells
  you what each *tier* did, not a flood of per-retry noise.
- **The breaker fails fast on purpose.** A dependency that has failed 5
  times in a row is down. Continuing to call it doesn't make it less down —
  it just adds its timeout to every request's latency. Skipping it (and
  probing again after a cooldown) is the polite version of giving up.
- **Deterministic tests.** `Chain` takes injectable `clock` and `sleep_fn`
  parameters, so every timing behavior — backoff, cooldowns, latency
  accounting — is tested with a fake clock, deterministically, in
  milliseconds. Nothing in the test suite sleeps (except the two tests that
  prove the real timeout actually cuts off a genuinely slow call).

## Timeout caveat (read this)

Python can't safely kill an arbitrary function mid-call. `timeout=` runs the
tier on a daemon thread and stops *waiting* after N seconds — the chain
moves on immediately, but the abandoned call keeps running in the background
until it finishes on its own. That's fine for idempotent reads (an API call
you'll ignore the late answer to), and wrong for anything with side effects
you can't afford to have happen twice. If your tier needs true
cancellation, enforce the timeout inside the tier itself (e.g.
`requests.get(..., timeout=2)`) instead of relying on Relay's.

## Install

```bash
pip install -e ".[dev]"
```

Python 3.9+. No runtime dependencies.

## Try it

```bash
python examples/demo.py   # a 3-tier chain with a down API — watch the breaker open
pytest -v                 # 27 tests, all deterministic
```

## License

MIT — see [LICENSE](LICENSE).
