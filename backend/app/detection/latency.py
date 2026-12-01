"""Exact SLO-boundary arithmetic for explicit-bucket histograms."""

from bisect import bisect_left
from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction
import math
from typing import Literal

from app.detection.burn_rate import (
	BurnRateConfig,
	BurnRatePair,
	BurnRateResult,
	WindowStats,
	evaluate_burn_rate,
)
from app.detection.contracts import (
	AlgorithmIdentity,
	ReasonCode,
	RuleIdentity,
	WindowBounds,
	utc_datetime,
)
from app.detection.windows import (
	MeasurementInterval,
	assess_coverage,
	select_relevant_measurements,
)


@dataclass(frozen=True, slots=True)
class HistogramObservation:
	series_key: tuple[str, ...]
	time: datetime
	start_time: datetime
	boundaries: tuple[float, ...]
	bucket_counts: tuple[int, ...]
	temporality: Literal["delta", "cumulative"]

	def __post_init__(self) -> None:
		time = utc_datetime(self.time)
		start_time = utc_datetime(self.start_time)
		boundaries = tuple(self.boundaries)
		counts = tuple(self.bucket_counts)
		if start_time >= time:
			raise ValueError("histogram interval start must precede its time")
		if self.temporality not in {"delta", "cumulative"}:
			raise ValueError("unsupported histogram temporality")
		if len(counts) != len(boundaries) + 1:
			raise ValueError("histogram requires one overflow bucket")
		if any(type(count) is not int or count < 0 for count in counts):
			raise ValueError("histogram bucket counts must be non-negative integers")
		if any(not math.isfinite(boundary) for boundary in boundaries):
			raise ValueError("histogram boundaries must be finite")
		if any(a >= b for a, b in zip(boundaries, boundaries[1:])):
			raise ValueError("histogram boundaries must be strictly increasing")
		object.__setattr__(self, "time", time)
		object.__setattr__(self, "start_time", start_time)
		object.__setattr__(self, "boundaries", boundaries)
		object.__setattr__(self, "bucket_counts", counts)
		object.__setattr__(self, "series_key", tuple(self.series_key))


@dataclass(frozen=True, slots=True)
class HistogramWindowInput:
	duration: timedelta
	window: WindowBounds
	samples: tuple[HistogramObservation, ...]
	available: bool = True

	def __post_init__(self) -> None:
		if self.duration <= timedelta(0):
			raise ValueError("histogram window duration must be positive")
		if self.window.end - self.window.start != self.duration:
			raise ValueError("histogram duration must match its window bounds")
		object.__setattr__(self, "samples", tuple(self.samples))


@dataclass(frozen=True, slots=True)
class HistogramAggregate:
	total: int
	at_or_below_boundary: int
	coverage: Fraction
	valid: bool
	reason_codes: tuple[ReasonCode, ...]


def aggregate_histogram(
	samples: tuple[HistogramObservation, ...],
	window: WindowBounds,
	boundary: float,
) -> HistogramAggregate:
	if not math.isfinite(boundary):
		raise ValueError("SLO boundary must be finite")
	samples = select_relevant_measurements(samples, window)
	if not samples:
		return HistogramAggregate(
			0,
			0,
			Fraction(0),
			False,
			(ReasonCode.MISSING_DATA,),
		)
	reasons: list[ReasonCode] = []
	if any(a.time > b.time for a, b in zip(samples, samples[1:])):
		reasons.append(ReasonCode.OUT_OF_ORDER)
	unique: dict[tuple[tuple[str, ...], datetime], HistogramObservation] = {}
	for sample in samples:
		key = (sample.series_key, sample.time)
		prior = unique.get(key)
		if prior is not None:
			if prior == sample:
				if ReasonCode.DUPLICATE_SAMPLE not in reasons:
					reasons.append(ReasonCode.DUPLICATE_SAMPLE)
				continue
			return HistogramAggregate(
				0,
				0,
				Fraction(0),
				False,
				tuple(dict.fromkeys((*reasons, ReasonCode.CONFLICTING_SAMPLE))),
			)
		unique[key] = sample
	ordered = sorted(unique.values(), key=lambda sample: sample.time)
	if (
		len({sample.series_key for sample in ordered}) != 1
		or len({sample.temporality for sample in ordered}) != 1
	):
		return HistogramAggregate(
			0,
			0,
			Fraction(0),
			False,
			tuple(dict.fromkeys((*reasons, ReasonCode.INCOMPATIBLE_SERIES))),
		)
	layouts = {sample.boundaries for sample in ordered}
	if len(layouts) != 1:
		return HistogramAggregate(
			0,
			0,
			Fraction(0),
			False,
			tuple(
				dict.fromkeys(
					(*reasons, ReasonCode.INCOMPATIBLE_BUCKET_LAYOUT)
				)
			),
		)
	boundaries = ordered[0].boundaries
	boundary_index = bisect_left(boundaries, boundary)
	if (
		boundary_index >= len(boundaries)
		or boundaries[boundary_index] != boundary
	):
		return HistogramAggregate(
			0,
			0,
			Fraction(0),
			False,
			tuple(dict.fromkeys((*reasons, ReasonCode.MISSING_BOUNDARY))),
		)

	intervals: list[MeasurementInterval] = []
	bucket_counts_by_interval: list[tuple[int, int]] = []
	previous: HistogramObservation | None = None
	for sample in ordered:
		if previous is None:
			if (
				sample.temporality == "cumulative"
				and sample.start_time >= window.start
				and sample.time <= window.end
			):
				intervals.append(
					MeasurementInterval(
						WindowBounds(sample.start_time, sample.time),
						sample.series_key,
					)
				)
				bucket_counts_by_interval.append(
					(
						sum(sample.bucket_counts),
						sum(sample.bucket_counts[: boundary_index + 1]),
					)
				)
			elif sample.temporality == "cumulative" and sample.time > window.start:
				reasons.append(ReasonCode.PARTIAL_INTERVAL)
			elif sample.temporality == "delta":
				if sample.start_time >= window.start and sample.time <= window.end:
					intervals.append(
						MeasurementInterval(
							WindowBounds(sample.start_time, sample.time),
							sample.series_key,
						)
					)
					bucket_counts_by_interval.append(
						(
							sum(sample.bucket_counts),
							sum(sample.bucket_counts[: boundary_index + 1]),
						)
					)
				else:
					reasons.append(ReasonCode.PARTIAL_INTERVAL)
			previous = sample
			continue

		if sample.temporality == "delta":
			if sample.start_time >= window.start and sample.time <= window.end:
				intervals.append(
					MeasurementInterval(
						WindowBounds(sample.start_time, sample.time),
						sample.series_key,
					)
				)
				bucket_counts_by_interval.append(
					(
						sum(sample.bucket_counts),
						sum(sample.bucket_counts[: boundary_index + 1]),
					)
				)
			else:
				reasons.append(ReasonCode.PARTIAL_INTERVAL)
			previous = sample
			continue

		if sample.start_time != previous.start_time:
			reasons.append(ReasonCode.RESET_DETECTED)
			if (
				sample.start_time >= previous.time
				and sample.start_time >= window.start
				and sample.time <= window.end
			):
				intervals.append(
					MeasurementInterval(
						WindowBounds(sample.start_time, sample.time),
						sample.series_key,
					)
				)
				bucket_counts_by_interval.append(
					(
						sum(sample.bucket_counts),
						sum(sample.bucket_counts[: boundary_index + 1]),
					)
				)
			elif sample.time > window.start:
				reasons.append(ReasonCode.AMBIGUOUS_RESET)
			previous = sample
			continue
		delta_counts = tuple(
			current - prior
			for current, prior in zip(
				sample.bucket_counts,
				previous.bucket_counts,
				strict=True,
			)
		)
		if any(count < 0 for count in delta_counts):
			reasons.append(ReasonCode.AMBIGUOUS_RESET)
			previous = sample
			continue
		interval = WindowBounds(previous.time, sample.time)
		if interval.start >= window.start and interval.end <= window.end:
			intervals.append(MeasurementInterval(interval, sample.series_key))
			bucket_counts_by_interval.append(
				(
					sum(delta_counts),
					sum(delta_counts[: boundary_index + 1]),
				)
			)
		elif interval.start < window.end and interval.end > window.start:
			reasons.append(ReasonCode.PARTIAL_INTERVAL)
		previous = sample

	coverage_result = assess_coverage(window, tuple(intervals))
	if coverage_result.gaps:
		reasons.append(ReasonCode.GAP_DETECTED)
	if coverage_result.overlaps:
		reasons.append(ReasonCode.OVERLAPPING_INTERVALS)
	if coverage_result.incompatible_series:
		reasons.append(ReasonCode.INCOMPATIBLE_SERIES)
	ordered_measurements = sorted(
		zip(intervals, bucket_counts_by_interval, strict=True),
		key=lambda item: (item[0].bounds.start, item[0].bounds.end),
	)
	total_counts: list[int] = []
	good_counts: list[int] = []
	covered_until: datetime | None = None
	for interval, counts in ordered_measurements:
		if covered_until is not None and interval.bounds.start < covered_until:
			continue
		total_counts.append(counts[0])
		good_counts.append(counts[1])
		covered_until = interval.bounds.end
	invalid_flags = {
		ReasonCode.CONFLICTING_SAMPLE,
		ReasonCode.INCOMPATIBLE_SERIES,
		ReasonCode.OVERLAPPING_INTERVALS,
		ReasonCode.AMBIGUOUS_RESET,
	}
	return HistogramAggregate(
		total=sum(total_counts),
		at_or_below_boundary=sum(good_counts),
		coverage=coverage_result.coverage,
		valid=not invalid_flags.intersection(reasons),
		reason_codes=tuple(dict.fromkeys(reasons)),
	)


def evaluate_latency_slo(
	inputs: tuple[HistogramWindowInput, ...],
	evaluated_at: datetime,
	watermark: datetime,
	*,
	boundary: float = 0.5,
	unit: str = "s",
	metric_name: str = "http.server.request.duration",
	config: BurnRateConfig = BurnRateConfig(),
	rule: RuleIdentity | None = None,
	algorithm: AlgorithmIdentity | None = None,
) -> BurnRateResult:
	if unit != "s" or metric_name != "http.server.request.duration":
		raise ValueError(
			"latency SLO requires http.server.request.duration in seconds"
		)
	from app.detection.contracts import DEFAULT_ALGORITHM, DEFAULT_RULE

	active_rule = DEFAULT_RULE if rule is None else rule
	active_algorithm = DEFAULT_ALGORITHM if algorithm is None else algorithm
	stats_by_duration: dict[timedelta, WindowStats] = {}
	for item in inputs:
		if item.duration <= timedelta(0):
			raise ValueError("histogram window duration must be positive")
		if item.duration in stats_by_duration:
			raise ValueError("latency inputs must have unique window durations")
		if not item.available:
			stats_by_duration[item.duration] = WindowStats(
				total=0,
				bad=0,
				coverage=0,
				valid=False,
				bounds=item.window,
				reason_codes=(ReasonCode.TELEMETRY_UNAVAILABLE,),
			)
			continue
		aggregate = aggregate_histogram(item.samples, item.window, boundary)
		stats_by_duration[item.duration] = WindowStats(
			total=aggregate.total,
			bad=aggregate.total - aggregate.at_or_below_boundary,
			coverage=aggregate.coverage,
			valid=aggregate.valid,
			bounds=item.window,
			reason_codes=aggregate.reason_codes,
		)
	pairs = tuple(
		BurnRatePair(
			severity=tier.severity,
			long_stats=stats_by_duration.get(tier.long_window),
			short_stats=stats_by_duration.get(tier.short_window),
		)
		for tier in config.tiers
	)
	return evaluate_burn_rate(
		pairs,
		evaluated_at,
		watermark,
		config=config,
		rule=active_rule,
		algorithm=active_algorithm,
	)
