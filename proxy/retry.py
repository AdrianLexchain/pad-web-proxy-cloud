"""Retry policy: bounded attempts, exponential backoff with full jitter."""
import random

RETRYABLE_STATUS = frozenset({502, 503, 504})
IDEMPOTENT_METHODS = frozenset({"GET", "HEAD"})


def backoff_delay(attempt: int, base_s: float, cap_s: float, rng=random.random) -> float:
    """Delay before retry number `attempt` (1, 2, ...): random in [0, min(cap, base * 2^(attempt-1))].

    Full jitter spreads the retries of many clients in time, so a recovering
    node is not hit by a synchronized wave of repeated requests.
    """
    return rng() * min(cap_s, base_s * 2 ** (attempt - 1))
