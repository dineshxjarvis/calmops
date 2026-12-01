from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction
import json
from uuid import UUID, uuid4

import pytest

from app.detection.burn_rate import (
	BurnRateConfig,
	BurnRatePair,
	BurnRateTier,
	RequestEligibility,
	RequestObservation,
	WindowStats,
	aggregate_request_window,
	evaluate_burn_rate,
)
from app.detection.contracts import (
	AlgorithmIdentity,
	DataQuality,
	DetectionDecision,
	DetectionStatus,
	NamedValue,
	ReasonCode,
	RuleIdentity,
	Severity,
	WindowBounds,
)
from app.detection.counters import CounterSample, aggregate_counter
from app.detection.heartbeat import (
	HeartbeatConfig,
	HeartbeatObservation,
	HeartbeatState,
	PipelineHealth,
	evaluate_heartbeat,
)
from app.detection.latency import (
	HistogramObservation,
	HistogramWindowInput,
	aggregate_histogram,
	evaluate_latency_slo,
)
from app.detection.log_burst import (
	ErrorLogRecord,
	LogGroupIdentity,
	LogObservationWindow,
	evaluate_log_burst,
	normalize_error_signature,
)
from app.detection.receipts import (
	detection_receipt_digest,
	make_detection_receipt,
	rule_configuration_digest,
)
from app.detection.static_threshold import (
	Comparison,
	ThresholdConfig,
	ThresholdObservation,
	evaluate_static_threshold,
)
from app.detection.windows import (
	Lateness,
	MeasurementInterval,
	TimedObservation,
	assess_coverage,
	build_window_plan,
	classify_lateness,
	select_window,
)


UTC = timezone.utc
T0 = datetime(2026, 1, 1, tzinfo=UTC)
SERVICE_ID = UUID("11111111-1111-4111-8111-111111111111")
TENANT_ID = UUID("22222222-2222-4222-8222-222222222222")
IDENTITY = LogGroupIdentity(SERVICE_ID, TENANT_ID, "production")


def _window(start: datetime = T0, seconds: int = 60) -> WindowBounds:
	return WindowBounds(start, start + timedelta(seconds=seconds))


def _simple_burn_config(
	*,
	target: Fraction = Fraction(999, 1000),
	threshold: Fraction = Fraction(2),
) -> BurnRateConfig:
	return BurnRateConfig(
		slo_target=target,
		minimum_requests=1,
		minimum_coverage=Fraction(4, 5),
		tiers=(
			BurnRateTier(
				Severity.CRITICAL,
				timedelta(hours=1),
				timedelta(minutes=5),
				threshold,
			),
		),
	)


def _stats(
	total: int,
	bad: int,
	*,
	coverage: Fraction = Fraction(1),
	window: WindowBounds | None = None,
) -> WindowStats:
	return WindowStats(total, bad, coverage, True, window)


def test_window_plan_uses_injected_time_and_half_open_utc_boundaries() -> None:
	plan = build_window_plan(
		T0 + timedelta(minutes=5, seconds=17),
		timedelta(minutes=5),
		watermark_delay=timedelta(seconds=120),
		evaluation_interval=timedelta(seconds=60),
	)
	assert plan.watermark == T0 + timedelta(minutes=3)
	assert plan.window == WindowBounds(T0 - timedelta(minutes=2), T0 + timedelta(minutes=3))
	assert plan.window.contains(plan.window.start)
	assert not plan.window.contains(plan.window.end)


def test_late_events_are_classified_and_outside_window_are_excluded() -> None:
	window = _window()
	observations = (
		TimedObservation(T0, T0 + timedelta(seconds=121), "late"),
		TimedObservation(T0 + timedelta(seconds=59), T0 + timedelta(seconds=60), "on-time"),
		TimedObservation(T0 + timedelta(seconds=60), T0 + timedelta(seconds=60), "outside"),
	)
	selected = select_window(observations, window)
	assert tuple(item.value for item in selected.included) == ("late", "on-time")
	assert tuple(item.value for item in selected.excluded) == ("outside",)
	assert selected.late_count == 1
	assert classify_lateness(
		T0,
		T0 + timedelta(seconds=120),
	) == Lateness.ON_TIME
	assert classify_lateness(
		T0,
		T0 + timedelta(seconds=121),
	) == Lateness.LATE


def test_coverage_uses_measurement_intervals_and_detects_gaps_and_overlap() -> None:
	window = _window(seconds=10)
	assessment = assess_coverage(
		window,
		(
			MeasurementInterval(_window(seconds=6), ("service-a",)),
			MeasurementInterval(
				WindowBounds(T0 + timedelta(seconds=5), T0 + timedelta(seconds=10)),
				("service-a",),
			),
		),
	)
	assert assessment.coverage == 1
	assert assessment.overlaps
	assert ReasonCode.OVERLAPPING_INTERVALS in assessment.quality.flags

	gapped = assess_coverage(
		window,
		(
			MeasurementInterval(
				WindowBounds(T0, T0 + timedelta(seconds=4)),
				("service-a",),
			),
			MeasurementInterval(
				WindowBounds(T0 + timedelta(seconds=6), T0 + timedelta(seconds=10)),
				("service-a",),
			),
		),
	)
	assert gapped.coverage == Fraction(4, 5)
	assert gapped.gaps == (
		WindowBounds(T0 + timedelta(seconds=4), T0 + timedelta(seconds=6)),
	)


def test_coverage_reports_incompatible_series_instead_of_combining_them() -> None:
	result = assess_coverage(
		_window(),
		(
			MeasurementInterval(_window(), ("service-a", "production")),
			MeasurementInterval(_window(), ("service-b", "production")),
		),
	)
	assert result.incompatible_series
	assert ReasonCode.INCOMPATIBLE_SERIES in result.quality.flags


def test_counter_aggregation_preserves_integers_above_float_precision() -> None:
	window = _window()
	value = 2**53 + 1
	result = aggregate_counter(
		(
			CounterSample(
				("requests", "production"),
				window.end,
				value,
				"delta",
				window.start,
			),
		),
		window,
	)
	assert result.value == value
	assert type(result.value) is int
	assert result.coverage == 1
	assert result.valid


def test_cumulative_counter_uses_exact_differences() -> None:
	window = _window()
	base = 2**53
	result = aggregate_counter(
		(
			CounterSample(
				("requests",),
				window.start,
				base,
				"cumulative",
				T0 - timedelta(minutes=1),
			),
			CounterSample(
				("requests",),
				T0 + timedelta(seconds=30),
				base + 1,
				"cumulative",
				T0 - timedelta(minutes=1),
			),
			CounterSample(
				("requests",),
				window.end,
				base + 1,
				"cumulative",
				T0 - timedelta(minutes=1),
			),
		),
		window,
	)
	assert result.value == 1
	assert type(result.value) is int
	assert result.coverage == 1


def test_counter_marks_out_of_order_samples_but_sorts_deterministically() -> None:
	window = _window()
	first = CounterSample(
		("requests",), T0 + timedelta(seconds=30), 2, "delta", T0
	)
	second = CounterSample(
		("requests",), window.end, 3, "delta", T0 + timedelta(seconds=30)
	)
	result = aggregate_counter((second, first), window)
	assert result.value == 5
	assert ReasonCode.OUT_OF_ORDER in result.reason_codes
	assert result.valid


def test_counter_deduplicates_identical_samples_and_rejects_conflicts() -> None:
	window = _window()
	sample = CounterSample(("requests",), window.end, 4, "delta", window.start)
	duplicate = aggregate_counter((sample, sample), window)
	assert duplicate.value == 4
	assert ReasonCode.DUPLICATE_SAMPLE in duplicate.reason_codes

	conflict = CounterSample(("requests",), window.end, 5, "delta", window.start)
	result = aggregate_counter((sample, conflict), window)
	assert not result.valid
	assert ReasonCode.CONFLICTING_SAMPLE in result.reason_codes


def test_counter_rejects_incompatible_series_and_ambiguous_reset() -> None:
	window = _window()
	first = CounterSample(("a",), T0 + timedelta(seconds=30), 5, "cumulative", T0)
	other = CounterSample(
		("b",), window.end, 10, "cumulative", T0
	)
	incompatible = aggregate_counter((first, other), window)
	assert not incompatible.valid
	assert ReasonCode.INCOMPATIBLE_SERIES in incompatible.reason_codes

	decrease = CounterSample(
		("a",), window.end, 3, "cumulative", T0
	)
	reset = aggregate_counter((first, decrease), window)
	assert not reset.valid
	assert ReasonCode.AMBIGUOUS_RESET in reset.reason_codes


def test_counter_accepts_known_reset_interval_without_losing_counts() -> None:
	window = _window(seconds=120)
	first = CounterSample(
		("requests",), T0 + timedelta(seconds=30), 100, "cumulative", T0
	)
	after_reset = CounterSample(
		("requests",),
		T0 + timedelta(seconds=90),
		7,
		"cumulative",
		T0 + timedelta(seconds=60),
	)
	result = aggregate_counter((first, after_reset), window)
	assert result.value == 107
	assert result.valid
	assert ReasonCode.RESET_DETECTED in result.reason_codes


def test_counter_rejects_partial_delta_intervals_without_extrapolation() -> None:
	window = _window()
	sample = CounterSample(
		("requests",),
		window.end + timedelta(seconds=10),
		100,
		"delta",
		window.start + timedelta(seconds=10),
	)
	result = aggregate_counter((sample,), window)
	assert result.value == 0
	assert result.coverage == 0
	assert ReasonCode.PARTIAL_INTERVAL in result.reason_codes


def test_counter_detects_overlapping_delta_intervals_without_double_counting() -> None:
	window = _window()
	result = aggregate_counter(
		(
			CounterSample(
				("requests",),
				T0 + timedelta(seconds=40),
				10,
				"delta",
				T0,
			),
			CounterSample(
				("requests",),
				window.end,
				20,
				"delta",
				T0 + timedelta(seconds=30),
			),
		),
		window,
	)
	assert result.value == 10
	assert result.coverage == 1
	assert not result.valid
	assert ReasonCode.OVERLAPPING_INTERVALS in result.reason_codes


def test_window_stats_rejects_negative_counts() -> None:
	with pytest.raises(ValueError, match="cannot be negative"):
		WindowStats(total=-1, bad=-1, coverage=Fraction(1))


def test_counter_reset_before_prior_sample_is_ambiguous() -> None:
	window = _window(seconds=120)
	first = CounterSample(
		("requests",),
		T0 + timedelta(seconds=60),
		100,
		"cumulative",
		T0,
	)
	backdated_reset = CounterSample(
		("requests",),
		window.end,
		5,
		"cumulative",
		T0 + timedelta(seconds=30),
	)
	result = aggregate_counter((first, backdated_reset), window)
	assert not result.valid
	assert ReasonCode.AMBIGUOUS_RESET in result.reason_codes


def test_counter_ignores_historical_and_future_conflicts_and_resets() -> None:
	window = WindowBounds(
		T0 + timedelta(seconds=100),
		T0 + timedelta(seconds=160),
	)
	result = aggregate_counter(
		(
			CounterSample(
				("requests",),
				T0 + timedelta(seconds=1),
				100,
				"cumulative",
				T0,
			),
			CounterSample(
				("requests",),
				T0 + timedelta(seconds=10),
				1,
				"cumulative",
				T0 + timedelta(seconds=9),
			),
			CounterSample(
				("requests",),
				T0 + timedelta(seconds=10),
				2,
				"cumulative",
				T0 + timedelta(seconds=9),
			),
			CounterSample(
				("requests",),
				T0 + timedelta(seconds=20),
				3,
				"cumulative",
				T0 + timedelta(seconds=10),
			),
			CounterSample(
				("requests",),
				window.start,
				5,
				"cumulative",
				T0 + timedelta(seconds=10),
			),
			CounterSample(
				("requests",),
				T0 + timedelta(seconds=130),
				8,
				"cumulative",
				T0 + timedelta(seconds=10),
			),
			CounterSample(
				("requests",),
				window.end,
				10,
				"cumulative",
				T0 + timedelta(seconds=10),
			),
			CounterSample(
				("requests",),
				T0 + timedelta(seconds=170),
				1,
				"cumulative",
				T0 + timedelta(seconds=169),
			),
		),
		window,
	)
	assert result.value == 5
	assert result.coverage == 1
	assert result.valid
	assert ReasonCode.AMBIGUOUS_RESET not in result.reason_codes


def test_availability_burn_rate_exact_threshold_boundary_fires() -> None:
	config = _simple_burn_config(target=Fraction(999, 1000), threshold=Fraction(2))
	stats = _stats(500, 1)
	result = evaluate_burn_rate(
		(BurnRatePair(Severity.CRITICAL, stats, stats),),
		T0 + timedelta(minutes=10),
		T0 + timedelta(minutes=8),
		config=config,
	)
	assert result.tiers[0].long_burn_rate == 2
	assert result.decision.status == DetectionStatus.FIRING
	assert result.decision.severity == Severity.CRITICAL


def test_default_critical_threshold_14_4_is_exact_and_inclusive() -> None:
	config = BurnRateConfig(
		tiers=(
			BurnRateTier(
				Severity.CRITICAL,
				timedelta(hours=1),
				timedelta(minutes=5),
				Fraction(72, 5),
			),
		)
	)
	stats = _stats(625, 9)
	result = evaluate_burn_rate(
		(BurnRatePair(Severity.CRITICAL, stats, stats),),
		T0,
		T0,
		config=config,
	)
	assert result.tiers[0].long_burn_rate == Fraction(72, 5)
	assert result.decision.status == DetectionStatus.FIRING


def test_burn_rate_requires_both_windows_and_selects_highest_firing_tier() -> None:
	critical = BurnRateTier(
		Severity.CRITICAL,
		timedelta(hours=1),
		timedelta(minutes=5),
		Fraction(10),
	)
	high = BurnRateTier(
		Severity.HIGH,
		timedelta(hours=6),
		timedelta(minutes=30),
		Fraction(5),
	)
	config = BurnRateConfig(tiers=(critical, high))
	high_long = _stats(100, 1)
	high_short = _stats(100, 0)
	critical_stats = _stats(100, 2)
	result = evaluate_burn_rate(
		(
			BurnRatePair(Severity.CRITICAL, critical_stats, critical_stats),
			BurnRatePair(Severity.HIGH, high_long, high_short),
		),
		T0,
		T0,
		config=config,
	)
	assert result.tiers[0].status == DetectionStatus.FIRING
	assert result.tiers[1].status == DetectionStatus.HEALTHY

	firing_both = _stats(100, 2)
	result = evaluate_burn_rate(
		(
			BurnRatePair(Severity.CRITICAL, firing_both, firing_both),
			BurnRatePair(Severity.HIGH, firing_both, firing_both),
		),
		T0,
		T0,
		config=config,
	)
	assert result.decision.severity == Severity.CRITICAL


def test_burn_rate_requires_long_and_short_windows_to_both_fire() -> None:
	config = _simple_burn_config(threshold=Fraction(2))
	result = evaluate_burn_rate(
		(
			BurnRatePair(
				Severity.CRITICAL,
				_stats(500, 2),
				_stats(500, 0),
			),
		),
		T0,
		T0,
		config=config,
	)
	assert result.tiers[0].long_burn_rate == 4
	assert result.tiers[0].short_burn_rate == 0
	assert result.tiers[0].status == DetectionStatus.HEALTHY
	assert result.decision.status == DetectionStatus.HEALTHY


@pytest.mark.parametrize(
	("total", "coverage", "reason"),
	[
		(0, Fraction(1), ReasonCode.ZERO_TRAFFIC),
		(10, Fraction(1, 2), ReasonCode.INSUFFICIENT_COVERAGE),
		(10, Fraction(1), ReasonCode.MISSING_DATA),
	],
)
def test_burn_rate_preserves_unknown_for_zero_or_inadequate_data(
	total: int,
	coverage: Fraction,
	reason: ReasonCode,
) -> None:
	config = _simple_burn_config()
	stats = None if reason == ReasonCode.MISSING_DATA else _stats(
		total, 0, coverage=coverage
	)
	result = evaluate_burn_rate(
		(BurnRatePair(Severity.CRITICAL, stats, stats),),
		T0,
		T0,
		config=config,
	)
	assert result.decision.status == DetectionStatus.UNKNOWN
	assert reason in result.decision.reason_codes


def test_no_firing_tier_does_not_hide_unknown_higher_tier() -> None:
	config = BurnRateConfig(
		tiers=(
			BurnRateTier(
				Severity.CRITICAL,
				timedelta(hours=1),
				timedelta(minutes=5),
				Fraction(10),
			),
			BurnRateTier(
				Severity.LOW,
				timedelta(hours=72),
				timedelta(hours=6),
				Fraction(1),
			),
		)
	)
	good = _stats(1000, 0)
	result = evaluate_burn_rate(
		(
			BurnRatePair(Severity.CRITICAL, None, None),
			BurnRatePair(Severity.LOW, good, good),
		),
		T0,
		T0,
		config=config,
	)
	assert result.decision.status == DetectionStatus.UNKNOWN


def test_request_eligibility_defaults_to_server_errors_and_excludes_healthchecks() -> None:
	window = _window()
	result = aggregate_request_window(
		(
			RequestObservation(T0, 200),
			RequestObservation(T0 + timedelta(seconds=1), 404),
			RequestObservation(T0 + timedelta(seconds=2), 500),
			RequestObservation(T0 + timedelta(seconds=3), 503, health_check=True),
		),
		window,
	)
	assert result.total == 3
	assert result.bad == 1
	assert aggregate_request_window(
		(RequestObservation(T0, 404),),
		window,
		eligibility=RequestEligibility(count_client_errors_as_bad=True),
	).bad == 1


def _histogram_sample(
	window: WindowBounds,
	counts: tuple[int, ...],
	*,
	time: datetime | None = None,
	start: datetime | None = None,
	temporality: str = "delta",
	boundaries: tuple[float, ...] = (0.1, 0.5, 1.0),
	series: tuple[str, ...] = ("service-a", "production"),
) -> HistogramObservation:
	return HistogramObservation(
		series,
		time or window.end,
		start or window.start,
		boundaries,
		counts,
		temporality,
	)


def test_histogram_latency_counts_at_exact_boundary_without_interpolation() -> None:
	window = _window()
	result = aggregate_histogram(
		(_histogram_sample(window, (90, 5, 5, 0)),),
		window,
		0.5,
	)
	assert result.total == 100
	assert result.at_or_below_boundary == 95
	assert result.valid
	assert result.coverage == 1


def test_latency_slo_uses_exact_threshold_and_seconds_metric() -> None:
	config = _simple_burn_config(
		target=Fraction(19, 20),
		threshold=Fraction(1),
	)
	long_window = WindowBounds(T0, T0 + timedelta(hours=1))
	short_window = WindowBounds(
		long_window.end,
		long_window.end + timedelta(minutes=5),
	)
	inputs = (
		HistogramWindowInput(
			timedelta(hours=1),
			long_window,
			(_histogram_sample(long_window, (90, 5, 5, 0)),),
		),
		HistogramWindowInput(
			timedelta(minutes=5),
			short_window,
			(_histogram_sample(short_window, (90, 5, 5, 0)),),
		),
	)
	result = evaluate_latency_slo(
		inputs,
		T0 + timedelta(hours=2),
		T0 + timedelta(hours=2),
		config=config,
	)
	assert result.decision.status == DetectionStatus.FIRING
	assert result.tiers[0].long_burn_rate == 1
	with pytest.raises(ValueError, match="seconds"):
		evaluate_latency_slo(
			inputs,
			T0 + timedelta(hours=2),
			T0 + timedelta(hours=2),
			unit="ms",
			config=config,
		)


def test_latency_returns_unknown_for_missing_exact_boundary() -> None:
	window = _window()
	result = aggregate_histogram(
		(
			_histogram_sample(
				window,
				(90, 10, 0),
				boundaries=(0.1, 1.0),
			),
		),
		window,
		0.5,
	)
	assert not result.valid
	assert ReasonCode.MISSING_BOUNDARY in result.reason_codes


def test_histogram_rejects_incompatible_layout_reset_and_duplicates() -> None:
	window = _window(seconds=120)
	first = _histogram_sample(
		window,
		(10, 5, 2, 0),
		time=T0 + timedelta(seconds=30),
		temporality="cumulative",
	)
	different_layout = _histogram_sample(
		window,
		(12, 6, 3, 0),
		time=window.end,
		temporality="cumulative",
		boundaries=(0.1, 0.4, 1.0),
	)
	layout_result = aggregate_histogram((first, different_layout), window, 0.5)
	assert ReasonCode.INCOMPATIBLE_BUCKET_LAYOUT in layout_result.reason_codes
	assert not layout_result.valid

	reset = _histogram_sample(
		window,
		(1, 0, 0, 0),
		time=window.end,
		start=T0 + timedelta(seconds=60),
		temporality="cumulative",
	)
	reset_result = aggregate_histogram((first, reset), window, 0.5)
	assert ReasonCode.RESET_DETECTED in reset_result.reason_codes
	assert reset_result.valid

	duplicate = aggregate_histogram((first, first), window, 0.5)
	assert ReasonCode.DUPLICATE_SAMPLE in duplicate.reason_codes


def test_cumulative_histogram_uses_bucket_differences_exactly() -> None:
	window = _window(seconds=120)
	result = aggregate_histogram(
		(
			_histogram_sample(
				window,
				(90, 5, 5, 0),
				time=T0 + timedelta(seconds=60),
				temporality="cumulative",
			),
			_histogram_sample(
				window,
				(180, 10, 10, 0),
				time=window.end,
				temporality="cumulative",
			),
		),
		window,
		0.5,
	)
	assert result.total == 200
	assert result.at_or_below_boundary == 190
	assert result.coverage == 1


def test_histogram_reset_with_backdated_start_is_ambiguous() -> None:
	window = _window(seconds=120)
	result = aggregate_histogram(
		(
			_histogram_sample(
				window,
				(10, 5, 2, 0),
				time=T0 + timedelta(seconds=60),
				temporality="cumulative",
			),
			_histogram_sample(
				window,
				(1, 0, 0, 0),
				time=window.end,
				start=T0 + timedelta(seconds=30),
				temporality="cumulative",
			),
		),
		window,
		0.5,
	)
	assert not result.valid
	assert ReasonCode.AMBIGUOUS_RESET in result.reason_codes


def test_histogram_ignores_historical_and_future_conflicts_and_resets() -> None:
	window = WindowBounds(
		T0 + timedelta(seconds=100),
		T0 + timedelta(seconds=160),
	)
	result = aggregate_histogram(
		(
			_histogram_sample(
				window,
				(100, 0, 0, 0),
				time=T0 + timedelta(seconds=1),
				start=T0,
				temporality="cumulative",
			),
			_histogram_sample(
				window,
				(1, 0, 0, 0),
				time=T0 + timedelta(seconds=10),
				start=T0 + timedelta(seconds=9),
				temporality="cumulative",
				boundaries=(0.2, 0.6, 1.2),
			),
			_histogram_sample(
				window,
				(2, 0, 0, 0),
				time=T0 + timedelta(seconds=10),
				start=T0 + timedelta(seconds=9),
				temporality="cumulative",
				boundaries=(0.2, 0.6, 1.2),
			),
			_histogram_sample(
				window,
				(3, 0, 0, 0),
				time=T0 + timedelta(seconds=20),
				start=T0 + timedelta(seconds=10),
				temporality="cumulative",
			),
			_histogram_sample(
				window,
				(5, 0, 0, 0),
				time=window.start,
				start=T0 + timedelta(seconds=10),
				temporality="cumulative",
			),
			_histogram_sample(
				window,
				(8, 1, 1, 0),
				time=T0 + timedelta(seconds=130),
				start=T0 + timedelta(seconds=10),
				temporality="cumulative",
			),
			_histogram_sample(
				window,
				(10, 2, 2, 0),
				time=window.end,
				start=T0 + timedelta(seconds=10),
				temporality="cumulative",
			),
			_histogram_sample(
				window,
				(1, 0, 0, 0),
				time=T0 + timedelta(seconds=170),
				start=T0 + timedelta(seconds=169),
				temporality="cumulative",
			),
		),
		window,
		0.5,
	)
	assert result.total == 9
	assert result.at_or_below_boundary == 7
	assert result.coverage == 1
	assert result.valid


def test_latency_incompatible_series_and_missing_coverage_are_not_healthy() -> None:
	window = _window()
	first = _histogram_sample(window, (90, 5, 5, 0), series=("a",))
	second = _histogram_sample(window, (90, 5, 5, 0), series=("b",))
	result = aggregate_histogram((first, second), window, 0.5)
	assert not result.valid
	assert ReasonCode.INCOMPATIBLE_SERIES in result.reason_codes

	config = _simple_burn_config(target=Fraction(19, 20))
	long_window = WindowBounds(T0, T0 + timedelta(hours=1))
	short_window = WindowBounds(
		long_window.end,
		long_window.end + timedelta(minutes=5),
	)
	decision = evaluate_latency_slo(
		(
			HistogramWindowInput(timedelta(hours=1), long_window, ()),
			HistogramWindowInput(
				timedelta(minutes=5),
				short_window,
				(),
				available=False,
			),
		),
		T0 + timedelta(hours=2),
		T0 + timedelta(hours=2),
		config=config,
	)
	assert decision.decision.status == DetectionStatus.UNKNOWN


def test_latency_rejects_duplicate_window_durations() -> None:
	window = _window(seconds=60)
	item = HistogramWindowInput(
		timedelta(minutes=1),
		window,
		(_histogram_sample(window, (90, 5, 5, 0)),),
	)
	with pytest.raises(ValueError, match="unique window durations"):
		evaluate_latency_slo(
			(item, item),
			window.end,
			window.end,
			config=_simple_burn_config(),
		)


def test_error_signature_is_deterministic_and_normalizes_variable_identifiers() -> None:
	first = normalize_error_signature(
		"Request 12345 failed for "
		"550e8400-e29b-41d4-a716-446655440000"
	)
	second = normalize_error_signature(
		"Request 98765 failed for "
		"550e8400-e29b-41d4-a716-446655440001"
	)
	assert first == second
	assert "{number}" in first and "{uuid}" in first


def _log_window(
	start: datetime,
	messages: tuple[str, ...],
	*,
	available: bool = True,
	severity: int = 17,
) -> LogObservationWindow:
	window = WindowBounds(start, start + timedelta(minutes=1))
	records = tuple(
		ErrorLogRecord(
			IDENTITY,
			start + timedelta(seconds=index),
			severity,
			message,
			event_id=f"{start.minute}-{index}",
		)
		for index, message in enumerate(messages)
	)
	return LogObservationWindow(window, records, available)


def test_log_burst_requires_sustained_windows_and_keeps_supporting_counts() -> None:
	first = _log_window(T0, tuple("Database timeout id 12345" for _ in range(5)))
	second = _log_window(
		T0 + timedelta(minutes=1),
		tuple("Database timeout id 98765" for _ in range(5)),
		severity=21,
	)
	result = evaluate_log_burst(
		IDENTITY,
		(first, second),
		T0 + timedelta(minutes=4),
		T0 + timedelta(minutes=2),
		minimum_count=5,
		sustained_windows=2,
	)
	assert result.decision.status == DetectionStatus.FIRING
	assert result.decision.reason_codes == (ReasonCode.LOG_BURST,)
	assert result.signatures[0].counts_by_window == (5, 5)
	assert result.signatures[0].supporting_event_ids == tuple(
		sorted(result.signatures[0].supporting_event_ids)
	)
	assert len(result.signatures[0].supporting_event_ids) == 10


def test_empty_available_log_window_is_healthy_but_unavailable_is_unknown() -> None:
	empty = _log_window(T0, ())
	healthy = evaluate_log_burst(
		IDENTITY,
		(empty,),
		T0 + timedelta(minutes=1),
		T0 + timedelta(minutes=1),
		sustained_windows=1,
		watermark_delay=timedelta(0),
	)
	assert healthy.decision.status == DetectionStatus.HEALTHY
	unavailable = _log_window(T0, (), available=False)
	unknown = evaluate_log_burst(
		IDENTITY,
		(unavailable,),
		T0 + timedelta(minutes=1),
		T0 + timedelta(minutes=1),
		sustained_windows=1,
		watermark_delay=timedelta(0),
	)
	assert unknown.decision.status == DetectionStatus.UNKNOWN
	assert ReasonCode.TELEMETRY_UNAVAILABLE in unknown.decision.reason_codes


def test_log_signature_cardinality_limit_produces_unknown() -> None:
	window = _log_window(
		T0,
		("database timeout alpha", "upstream unavailable beta"),
	)
	result = evaluate_log_burst(
		IDENTITY,
		(window,),
		T0 + timedelta(minutes=1),
		T0 + timedelta(minutes=1),
		sustained_windows=1,
		max_signature_cardinality=1,
		watermark_delay=timedelta(0),
	)
	assert result.decision.status == DetectionStatus.UNKNOWN
	assert ReasonCode.INVALID_DATA in result.decision.reason_codes
	assert result.signatures == ()


def test_log_bursts_ignore_other_trusted_groups_and_non_error_severity() -> None:
	other = ErrorLogRecord(
		LogGroupIdentity(uuid4(), TENANT_ID, "production"),
		T0,
		21,
		"error",
		event_id="other-event",
	)
	info = ErrorLogRecord(IDENTITY, T0, 9, "error", event_id="info-event")
	window = LogObservationWindow(_window(seconds=60), (other, info), True)
	result = evaluate_log_burst(
		IDENTITY,
		(window,),
		T0 + timedelta(minutes=1),
		T0 + timedelta(minutes=1),
		sustained_windows=1,
		watermark_delay=timedelta(0),
	)
	assert result.decision.status == DetectionStatus.HEALTHY
	assert result.signatures == ()


def test_log_burst_deduplicates_delivery_and_sorts_bounded_references() -> None:
	first_record = ErrorLogRecord(
		IDENTITY,
		T0 + timedelta(seconds=1),
		17,
		"database timeout",
		event_id="event-b",
	)
	second_record = ErrorLogRecord(
		IDENTITY,
		T0 + timedelta(minutes=1, seconds=1),
		17,
		"database timeout",
		event_id="event-a",
	)
	first = LogObservationWindow(
		WindowBounds(T0, T0 + timedelta(minutes=1)),
		(first_record,) * 5,
		True,
	)
	second = LogObservationWindow(
		WindowBounds(T0 + timedelta(minutes=1), T0 + timedelta(minutes=2)),
		(second_record,) * 5,
		True,
	)
	result = evaluate_log_burst(
		IDENTITY,
		(first, second),
		T0 + timedelta(minutes=4),
		T0 + timedelta(minutes=2),
		minimum_count=2,
		sustained_windows=2,
		max_supporting_event_references=1,
	)
	assert result.decision.status == DetectionStatus.HEALTHY
	assert result.signatures[0].counts_by_window == (1, 1)
	assert result.signatures[0].supporting_event_ids == ("event-a",)


def test_log_burst_conflicting_and_missing_ids_are_unknown_not_actionable() -> None:
	window = WindowBounds(T0, T0 + timedelta(minutes=1))
	conflict = evaluate_log_burst(
		IDENTITY,
		(
			LogObservationWindow(
				window,
				(
					ErrorLogRecord(
						IDENTITY, T0, 17, "timeout", event_id="same-id"
					),
					ErrorLogRecord(
						IDENTITY,
						T0 + timedelta(seconds=1),
						17,
						"database down",
						event_id="same-id",
					),
				),
				True,
			),
		),
		T0 + timedelta(minutes=3),
		T0 + timedelta(minutes=1),
		sustained_windows=1,
	)
	assert conflict.decision.status == DetectionStatus.UNKNOWN
	assert ReasonCode.CONFLICTING_SAMPLE in conflict.decision.reason_codes
	assert all(
		item.status == DetectionStatus.UNKNOWN for item in conflict.signatures
	)

	missing = evaluate_log_burst(
		IDENTITY,
		(
			LogObservationWindow(
				window,
				(ErrorLogRecord(IDENTITY, T0, 17, "timeout"),),
				True,
			),
		),
		T0 + timedelta(minutes=3),
		T0 + timedelta(minutes=1),
		sustained_windows=1,
	)
	assert missing.decision.status == DetectionStatus.UNKNOWN
	assert ReasonCode.INVALID_DATA in missing.decision.reason_codes


def test_log_burst_rejects_stale_missing_and_unavailable_windows_as_firing() -> None:
	window = _log_window(T0, tuple("database timeout" for _ in range(5)))
	stale = evaluate_log_burst(
		IDENTITY,
		(window,),
		T0 + timedelta(minutes=5),
		T0 + timedelta(minutes=3),
		sustained_windows=1,
	)
	assert stale.decision.status == DetectionStatus.UNKNOWN
	assert ReasonCode.STALE_EVALUATION in stale.decision.reason_codes
	assert all(item.status == DetectionStatus.UNKNOWN for item in stale.signatures)

	missing = evaluate_log_burst(
		IDENTITY,
		(window,),
		T0 + timedelta(minutes=4),
		T0 + timedelta(minutes=2),
		sustained_windows=2,
	)
	assert missing.decision.status == DetectionStatus.UNKNOWN
	assert ReasonCode.MISSING_DATA in missing.decision.reason_codes

	unavailable_window = LogObservationWindow(
		window.window,
		window.records,
		False,
	)
	unavailable = evaluate_log_burst(
		IDENTITY,
		(unavailable_window,),
		T0 + timedelta(minutes=3),
		T0 + timedelta(minutes=1),
		sustained_windows=1,
	)
	assert unavailable.decision.status == DetectionStatus.UNKNOWN
	assert all(
		item.status == DetectionStatus.UNKNOWN for item in unavailable.signatures
	)


def test_heartbeat_startup_grace_pipeline_suppression_and_configuration() -> None:
	config = HeartbeatConfig(
		configured_at=T0,
		startup_grace=timedelta(minutes=2),
	)
	startup = evaluate_heartbeat(
		config,
		HeartbeatState(),
		(),
		T0 + timedelta(minutes=1),
		PipelineHealth.HEALTHY,
		watermark_delay=timedelta(0),
	)
	assert startup.decision.status == DetectionStatus.SUPPRESSED
	assert ReasonCode.STARTUP_GRACE in startup.decision.reason_codes

	configured = HeartbeatConfig(configured_at=T0, startup_grace=timedelta(0))
	state = HeartbeatState(absence_evaluations=1)
	suppressed = evaluate_heartbeat(
		configured,
		state,
		(),
		T0 + timedelta(minutes=3),
		PipelineHealth.DEGRADED,
		watermark_delay=timedelta(0),
	)
	assert suppressed.decision.status == DetectionStatus.SUPPRESSED
	assert suppressed.state == state

	disabled = evaluate_heartbeat(
		HeartbeatConfig(configured_at=T0, enabled=False),
		HeartbeatState(),
		(),
		T0 + timedelta(minutes=5),
		PipelineHealth.HEALTHY,
		watermark_delay=timedelta(0),
	)
	assert disabled.decision.status == DetectionStatus.SUPPRESSED
	assert ReasonCode.DISABLED in disabled.decision.reason_codes
	unconfigured = evaluate_heartbeat(
		HeartbeatConfig(configured_at=T0, configured=False),
		HeartbeatState(),
		(),
		T0 + timedelta(minutes=5),
		PipelineHealth.HEALTHY,
		watermark_delay=timedelta(0),
	)
	assert unconfigured.decision.status == DetectionStatus.SUPPRESSED
	assert ReasonCode.NOT_CONFIGURED in unconfigured.decision.reason_codes


def test_heartbeat_absence_evaluation_is_idempotent_per_interval() -> None:
	config = HeartbeatConfig(
		configured_at=T0,
		startup_grace=timedelta(0),
		absence_threshold=timedelta(seconds=60),
		consecutive_absence_evaluations=2,
	)
	evaluate = lambda at, state: evaluate_heartbeat(
		config,
		state,
		(HeartbeatObservation("initial", T0),),
		at,
		PipelineHealth.HEALTHY,
		watermark_delay=timedelta(0),
	)
	first = evaluate(T0 + timedelta(minutes=2), HeartbeatState())
	assert first.decision.status == DetectionStatus.UNKNOWN
	repeated = evaluate(T0 + timedelta(minutes=2), first.state)
	assert repeated.state.absence_evaluations == first.state.absence_evaluations
	second = evaluate(T0 + timedelta(minutes=3), first.state)
	assert second.decision.status == DetectionStatus.FIRING
	assert second.state.absence_evaluations == 2


def test_heartbeat_does_not_count_out_of_order_evaluation_intervals() -> None:
	config = HeartbeatConfig(
		configured_at=T0,
		startup_grace=timedelta(0),
		absence_threshold=timedelta(seconds=60),
		consecutive_absence_evaluations=3,
	)
	evaluate = lambda at, state: evaluate_heartbeat(
		config,
		state,
		(HeartbeatObservation("initial", T0),),
		at,
		PipelineHealth.HEALTHY,
		watermark_delay=timedelta(0),
	)
	first = evaluate(T0 + timedelta(minutes=2), HeartbeatState())
	second = evaluate(T0 + timedelta(minutes=3), first.state)
	out_of_order = evaluate(T0 + timedelta(minutes=2), second.state)
	assert out_of_order.decision.status == DetectionStatus.SUPPRESSED
	assert ReasonCode.STALE_EVALUATION in out_of_order.decision.reason_codes
	assert out_of_order.state == second.state
	assert out_of_order.state.absence_evaluations == 2
	assert out_of_order.state.last_evaluation_window == second.state.last_evaluation_window


def test_heartbeat_gap_breaks_consecutive_absence_evaluations() -> None:
	config = HeartbeatConfig(
		configured_at=T0,
		startup_grace=timedelta(0),
		absence_threshold=timedelta(seconds=60),
		consecutive_absence_evaluations=2,
	)
	first = evaluate_heartbeat(
		config,
		HeartbeatState(),
		(HeartbeatObservation("initial", T0),),
		T0 + timedelta(minutes=2),
		PipelineHealth.HEALTHY,
		watermark_delay=timedelta(0),
	)
	after_gap = evaluate_heartbeat(
		config,
		first.state,
		(HeartbeatObservation("initial", T0),),
		T0 + timedelta(minutes=5),
		PipelineHealth.HEALTHY,
		watermark_delay=timedelta(0),
	)
	assert after_gap.decision.status == DetectionStatus.UNKNOWN
	assert after_gap.state.absence_evaluations == 1


def test_heartbeat_requires_three_distinct_recovery_observations() -> None:
	config = HeartbeatConfig(
		configured_at=T0,
		startup_grace=timedelta(0),
		recovery_observations=3,
	)
	state = HeartbeatState(
		last_heartbeat_time=T0,
		absence_evaluations=2,
		last_recovery_observation_time=T0,
		firing=True,
	)
	two = evaluate_heartbeat(
		config,
		state,
		(
			HeartbeatObservation("hb-1", T0 + timedelta(minutes=3)),
			HeartbeatObservation("hb-2", T0 + timedelta(minutes=3, seconds=30)),
		),
		T0 + timedelta(minutes=5),
		PipelineHealth.HEALTHY,
		watermark_delay=timedelta(0),
	)
	assert two.decision.status == DetectionStatus.FIRING
	assert two.state.recovery_observation_count == 2
	repeated = evaluate_heartbeat(
		config,
		two.state,
		(
			HeartbeatObservation("hb-1", T0 + timedelta(minutes=3)),
			HeartbeatObservation("hb-2", T0 + timedelta(minutes=4)),
		),
		T0 + timedelta(minutes=5),
		PipelineHealth.HEALTHY,
		watermark_delay=timedelta(0),
	)
	assert repeated.state.recovery_observation_count == 2
	three = evaluate_heartbeat(
		config,
		two.state,
		(
			HeartbeatObservation("hb-1", T0 + timedelta(minutes=3)),
			HeartbeatObservation("hb-2", T0 + timedelta(minutes=3, seconds=30)),
			HeartbeatObservation("hb-3", T0 + timedelta(minutes=4)),
		),
		T0 + timedelta(minutes=5),
		PipelineHealth.HEALTHY,
		watermark_delay=timedelta(0),
	)
	assert three.decision.status == DetectionStatus.HEALTHY
	assert not three.state.firing


def test_heartbeat_recovery_only_counts_observations_after_firing() -> None:
	config = HeartbeatConfig(
		configured_at=T0,
		startup_grace=timedelta(0),
		absence_threshold=timedelta(seconds=60),
		consecutive_absence_evaluations=2,
	)
	initial = HeartbeatObservation("initial", T0)
	first = evaluate_heartbeat(
		config,
		HeartbeatState(),
		(initial,),
		T0 + timedelta(minutes=2),
		PipelineHealth.HEALTHY,
		watermark_delay=timedelta(0),
	)
	firing = evaluate_heartbeat(
		config,
		first.state,
		(initial, HeartbeatObservation("late-before-firing", T0 + timedelta(minutes=1))),
		T0 + timedelta(minutes=3),
		PipelineHealth.HEALTHY,
		watermark_delay=timedelta(0),
	)
	assert firing.decision.status == DetectionStatus.FIRING
	assert firing.state.recovery_observation_count == 0

	stale = evaluate_heartbeat(
		config,
		firing.state,
		(
			initial,
			HeartbeatObservation("late-before-firing", T0 + timedelta(minutes=1)),
			HeartbeatObservation("another-pre-firing", T0 + timedelta(minutes=2)),
		),
		T0 + timedelta(minutes=4),
		PipelineHealth.HEALTHY,
		watermark_delay=timedelta(0),
	)
	assert stale.state.recovery_observation_count == 0

	recovered = evaluate_heartbeat(
		config,
		stale.state,
		(
			HeartbeatObservation("recovery-1", T0 + timedelta(minutes=3, seconds=30)),
			HeartbeatObservation("recovery-2", T0 + timedelta(minutes=4)),
			HeartbeatObservation("recovery-3", T0 + timedelta(minutes=4, seconds=30)),
		),
		T0 + timedelta(minutes=5),
		PipelineHealth.HEALTHY,
		watermark_delay=timedelta(0),
	)
	assert recovered.decision.status == DetectionStatus.HEALTHY


def test_heartbeat_never_recovers_while_absence_is_current() -> None:
	config = HeartbeatConfig(
		configured_at=T0,
		startup_grace=timedelta(0),
		absence_threshold=timedelta(seconds=60),
		recovery_observations=3,
	)
	state = HeartbeatState(
		last_heartbeat_time=T0 + timedelta(minutes=1),
		absence_evaluations=2,
		recovery_observation_count=3,
		last_evaluation_window=_window(),
		last_recovery_observation_time=T0 + timedelta(minutes=1),
		last_recovery_observation_id="last-good",
		firing=True,
	)
	result = evaluate_heartbeat(
		config,
		state,
		(),
		T0 + timedelta(minutes=4),
		PipelineHealth.HEALTHY,
		watermark_delay=timedelta(0),
	)
	assert result.decision.status == DetectionStatus.FIRING
	assert result.state.firing
	assert result.state.recovery_observation_count == 0
	assert ReasonCode.HEARTBEAT_ABSENT in result.decision.reason_codes


def test_heartbeat_resets_interrupted_recovery_and_ignores_duplicate_times() -> None:
	config = HeartbeatConfig(
		configured_at=T0,
		startup_grace=timedelta(0),
		recovery_observations=3,
	)
	state = HeartbeatState(
		last_heartbeat_time=T0 + timedelta(minutes=2),
		last_recovery_observation_time=T0 + timedelta(minutes=2),
		last_recovery_observation_id="firing-cursor",
		firing=True,
	)
	result = evaluate_heartbeat(
		config,
		state,
		(
			HeartbeatObservation("first", T0 + timedelta(minutes=2, seconds=30)),
			HeartbeatObservation("second", T0 + timedelta(minutes=2, seconds=30)),
			HeartbeatObservation("third", T0 + timedelta(minutes=3)),
			HeartbeatObservation("after-gap", T0 + timedelta(minutes=5)),
		),
		T0 + timedelta(minutes=5),
		PipelineHealth.HEALTHY,
		watermark_delay=timedelta(0),
	)
	assert result.decision.status == DetectionStatus.FIRING
	assert result.state.recovery_observation_count == 1
	assert result.state.last_recovery_observation_id == "after-gap"


def test_heartbeat_suppression_preserves_firing_state_during_pipeline_outage() -> None:
	config = HeartbeatConfig(configured_at=T0, startup_grace=timedelta(0))
	state = HeartbeatState(
		last_heartbeat_time=T0,
		absence_evaluations=2,
		recovery_observation_count=1,
		last_evaluation_window=_window(),
		last_recovery_observation_time=T0 + timedelta(seconds=30),
		last_recovery_observation_id="recovery-1",
		firing=True,
	)
	result = evaluate_heartbeat(
		config,
		state,
		(),
		T0 + timedelta(minutes=3),
		PipelineHealth.UNAVAILABLE,
		watermark_delay=timedelta(0),
	)
	assert result.decision.status == DetectionStatus.SUPPRESSED
	assert result.state == state


def test_heartbeat_includes_observation_at_the_watermark_boundary() -> None:
	config = HeartbeatConfig(
		configured_at=T0,
		startup_grace=timedelta(0),
		absence_threshold=timedelta(seconds=30),
	)
	watermark = T0 + timedelta(minutes=2)
	result = evaluate_heartbeat(
		config,
		HeartbeatState(),
		(HeartbeatObservation("at-watermark", watermark),),
		watermark,
		PipelineHealth.HEALTHY,
		watermark_delay=timedelta(0),
	)
	assert result.state.last_heartbeat_time == watermark
	assert result.decision.status == DetectionStatus.HEALTHY


def test_heartbeat_rejects_conflicting_duplicate_observation_ids() -> None:
	at = T0 + timedelta(minutes=3)
	with pytest.raises(ValueError, match="multiple timestamps"):
		evaluate_heartbeat(
			HeartbeatConfig(configured_at=T0, startup_grace=timedelta(0)),
			HeartbeatState(),
			(
				HeartbeatObservation("duplicate", T0),
				HeartbeatObservation("duplicate", T0 + timedelta(seconds=1)),
			),
			at,
			PipelineHealth.HEALTHY,
			watermark_delay=timedelta(0),
		)


def test_firing_heartbeat_state_requires_a_recovery_cursor() -> None:
	with pytest.raises(ValueError, match="requires a recovery cursor"):
		HeartbeatState(firing=True)


@pytest.mark.parametrize(
	("operator", "value", "fires"),
	[
		(Comparison.GREATER_THAN, 11, True),
		(Comparison.GREATER_THAN_OR_EQUAL, 10, True),
		(Comparison.LESS_THAN, 9, True),
		(Comparison.LESS_THAN_OR_EQUAL, 10, True),
		(Comparison.EQUAL, 10, True),
		(Comparison.NOT_EQUAL, 11, True),
	],
)
def test_static_threshold_comparison_operators_are_explicit(
	operator: Comparison,
	value: int,
	fires: bool,
) -> None:
	config = ThresholdConfig("cpu.utilization", operator, Decimal(10))
	result = evaluate_static_threshold(
		config,
		ThresholdObservation("cpu.utilization", value),
		T0,
		T0,
	)
	assert (result.status == DetectionStatus.FIRING) is fires


def test_static_threshold_missing_invalid_and_wrong_metric_are_unknown() -> None:
	config = ThresholdConfig(
		"cpu.utilization",
		Comparison.GREATER_THAN,
		Decimal("0.9"),
	)
	for observation in (
		None,
		ThresholdObservation("other.metric", 1.0),
		ThresholdObservation("cpu.utilization", 0.99, valid=False),
	):
		assert evaluate_static_threshold(
			config,
			observation,
			T0,
			T0,
		).status == DetectionStatus.UNKNOWN


@dataclass(frozen=True)
class ExampleRuleConfiguration:
	target: Fraction
	threshold: Fraction
	long_window: timedelta = timedelta(hours=1)
	short_window: timedelta = timedelta(minutes=5)
	minimum_requests: int = 1
	minimum_coverage: Fraction = Fraction(4, 5)


def _burn_config_from_example(
	config: ExampleRuleConfiguration,
) -> BurnRateConfig:
	return BurnRateConfig(
		slo_target=config.target,
		minimum_requests=config.minimum_requests,
		minimum_coverage=config.minimum_coverage,
		tiers=(
			BurnRateTier(
				Severity.CRITICAL,
				config.long_window,
				config.short_window,
				config.threshold,
			),
		),
	)


def _decision() -> DetectionDecision:
	return DetectionDecision(
		rule=RuleIdentity("test-rule", "4"),
		algorithm=AlgorithmIdentity("burn-rate", "2"),
		evaluated_at=T0 + timedelta(minutes=5),
		watermark=T0 + timedelta(minutes=3),
		windows=(_window(),),
		status=DetectionStatus.FIRING,
		severity=Severity.HIGH,
		reason_codes=(ReasonCode.THRESHOLD_MET,),
		quality=DataQuality(Fraction(9, 10)),
		thresholds=(NamedValue("budget", Fraction(1, 1000)),),
		observed=(NamedValue("burn_rate", Fraction(6)),),
	)


def test_receipt_serialization_hash_and_replay_are_deterministic() -> None:
	config = ExampleRuleConfiguration(Fraction(999, 1000), Fraction(6))
	evaluation = T0 + timedelta(hours=2, minutes=2)
	watermark = T0 + timedelta(hours=2)
	long_window = WindowBounds(watermark - config.long_window, watermark)
	short_window = WindowBounds(watermark - config.short_window, watermark)
	input_aggregates = (
		NamedValue("long_bad_requests", 6),
		NamedValue("long_total_requests", 1000),
		NamedValue("short_bad_requests", 6),
		NamedValue("short_total_requests", 1000),
	)
	long_stats = WindowStats(
		1000,
		6,
		config.minimum_coverage,
		bounds=long_window,
	)
	short_stats = WindowStats(
		1000,
		6,
		config.minimum_coverage,
		bounds=short_window,
	)
	identity = RuleIdentity("receipt-replay", "1")
	algorithm = AlgorithmIdentity("burn-rate", "1")
	original = evaluate_burn_rate(
		(
			BurnRatePair(
				Severity.CRITICAL,
				long_stats,
				short_stats,
			),
		),
		evaluation,
		watermark,
		config=_burn_config_from_example(config),
		rule=identity,
		algorithm=algorithm,
	)
	first = make_detection_receipt(
		original.decision,
		config,
		input_aggregates=input_aggregates,
		relevant_state=(NamedValue("previous_window_status", "healthy"),),
		supporting_event_references=("event-2", "event-1"),
	)
	configuration = json.loads(first.rule_configuration_canonical_json)
	replayed_config = ExampleRuleConfiguration(
		target=Fraction(
			configuration["target"]["numerator"],
			configuration["target"]["denominator"],
		),
		threshold=Fraction(
			configuration["threshold"]["numerator"],
			configuration["threshold"]["denominator"],
		),
		long_window=timedelta(
			microseconds=configuration["long_window"]["timedelta_microseconds"]
		),
		short_window=timedelta(
			microseconds=configuration["short_window"]["timedelta_microseconds"]
		),
		minimum_requests=configuration["minimum_requests"],
		minimum_coverage=Fraction(
			configuration["minimum_coverage"]["numerator"],
			configuration["minimum_coverage"]["denominator"],
		),
	)
	aggregates = {value.name: value.value for value in first.input_aggregates}
	windows_by_duration = {
		window.end - window.start: window for window in first.windows
	}
	replayed = evaluate_burn_rate(
		(
			BurnRatePair(
				Severity.CRITICAL,
				WindowStats(
					int(aggregates["long_total_requests"]),
					int(aggregates["long_bad_requests"]),
					replayed_config.minimum_coverage,
					bounds=windows_by_duration[replayed_config.long_window],
				),
				WindowStats(
					int(aggregates["short_total_requests"]),
					int(aggregates["short_bad_requests"]),
					replayed_config.minimum_coverage,
					bounds=windows_by_duration[replayed_config.short_window],
				),
			),
		),
		first.evaluated_at,
		first.watermark,
		config=_burn_config_from_example(replayed_config),
		rule=RuleIdentity(first.rule_id, first.rule_version),
		algorithm=AlgorithmIdentity(first.algorithm_name, first.algorithm_version),
	)
	replay = make_detection_receipt(
		replayed.decision,
		replayed_config,
		input_aggregates=first.input_aggregates,
		relevant_state=first.relevant_state,
		supporting_event_references=first.supporting_event_references,
	)
	assert original.decision.status == DetectionStatus.FIRING
	assert replayed.decision == original.decision
	assert first.rule_configuration_canonical_json
	assert rule_configuration_digest(config) == first.rule_configuration_hash
	assert detection_receipt_digest(first) == detection_receipt_digest(replay)
	assert first.input_aggregates == tuple(
		sorted(input_aggregates, key=lambda value: value.name)
	)
	assert first.supporting_event_references == ("event-1", "event-2")


def test_receipt_hash_changes_for_meaningful_configuration_or_input_changes() -> None:
	base = make_detection_receipt(
		_decision(),
		ExampleRuleConfiguration(Fraction(999, 1000), Fraction(6)),
		input_aggregates=(NamedValue("bad_requests", 6),),
	)
	changed_config = make_detection_receipt(
		_decision(),
		ExampleRuleConfiguration(Fraction(99, 100), Fraction(6)),
		input_aggregates=(NamedValue("bad_requests", 6),),
	)
	changed_input = make_detection_receipt(
		_decision(),
		ExampleRuleConfiguration(Fraction(999, 1000), Fraction(6)),
		input_aggregates=(NamedValue("bad_requests", 7),),
	)
	assert detection_receipt_digest(base) != detection_receipt_digest(changed_config)
	assert detection_receipt_digest(base) != detection_receipt_digest(changed_input)
