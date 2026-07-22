"""
Relay demo — run with: python examples/demo.py

Simulates a realistic 3-tier setup: a flaky "local model" that fails
sometimes, a "cheap API" that's currently down (its circuit breaker opens),
and a "premium API" that always works. Watch which tier serves each request.
"""
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from relay import AllTiersFailed, Chain, Tier  # noqa: E402

random.seed(7)


def local_model(prompt: str) -> str:
    if random.random() < 0.5:
        raise ConnectionError("local model server not responding")
    return f"[local] {prompt}"


def cheap_api(prompt: str) -> str:
    raise RuntimeError("503 service unavailable")  # this API is having a bad day


def premium_api(prompt: str) -> str:
    return f"[premium] {prompt}"


chain = Chain(
    [
        Tier("local", local_model),
        Tier("cheap-api", cheap_api, retries=1, breaker_threshold=2, breaker_cooldown=60),
        Tier("premium-api", premium_api),
    ],
    on_attempt=lambda a: print(
        f"    attempt: {a.tier:<12} {'ok' if a.succeeded else 'FAIL: ' + a.error}"
    ),
)

for i in range(1, 6):
    print(f"request {i}:")
    try:
        result = chain.run(f"answer #{i}")
        print(f"  -> served by '{result.tier}': {result.value}\n")
    except AllTiersFailed as exc:
        print(f"  -> everything failed: {exc}\n")

print("Note how 'cheap-api' stops being attempted after its breaker opens —")
print("no more wasted latency on a dependency that's clearly down.")
