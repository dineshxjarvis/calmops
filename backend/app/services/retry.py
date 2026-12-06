"""Shared capped exponential retry backoff."""

import random
from math import isfinite
from typing import Callable


MAX_BACKOFF_SECONDS = 300
RECONCILIATION_BASE_BACKOFF_SECONDS = 30


def exponential_backoff_delay(
	attempt_count: int,
	base_seconds: float,
	cap_seconds: float,
	random_source: Callable[[float, float], float] | None = None,
) -> float:
	if attempt_count < 0:
		raise ValueError("attempt_count must not be negative")
	if (
		not isfinite(base_seconds)
		or not isfinite(cap_seconds)
		or base_seconds <= 0
		or cap_seconds <= 0
	):
		raise ValueError("backoff base and cap must be finite and positive")

	exponent = min(max(attempt_count - 1, 0), 31)
	ceiling = min(base_seconds * 2**exponent, cap_seconds)
	lower_bound = ceiling / 2
	uniform = random.uniform if random_source is None else random_source
	delay = uniform(lower_bound, ceiling)
	if (
		not isfinite(delay)
		or delay < lower_bound
		or delay > ceiling
	):
		raise ValueError("random source returned a value outside the backoff bounds")
	return delay
