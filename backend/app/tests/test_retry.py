import pytest

from app.services.retry import exponential_backoff_delay


@pytest.mark.parametrize(
	("attempt_count", "expected_bounds"),
	[
		(1, (0.5, 1.0)),
		(5, (8.0, 16.0)),
		(50, (150.0, 300.0)),
	],
)
def test_exponential_backoff_caps_exponent_and_injects_jitter(
	attempt_count: int,
	expected_bounds: tuple[float, float],
) -> None:
	calls: list[tuple[float, float]] = []

	def choose_upper(lower: float, upper: float) -> float:
		calls.append((lower, upper))
		return upper

	delay = exponential_backoff_delay(
		attempt_count,
		base_seconds=1.0,
		cap_seconds=300.0,
		random_source=choose_upper,
	)

	assert delay == expected_bounds[1]
	assert calls == [expected_bounds]


def test_exponential_backoff_rejects_invalid_random_source_result() -> None:
	with pytest.raises(ValueError, match="outside the backoff bounds"):
		exponential_backoff_delay(
			1,
			base_seconds=1.0,
			cap_seconds=300.0,
			random_source=lambda lower, upper: upper + 1,
		)
