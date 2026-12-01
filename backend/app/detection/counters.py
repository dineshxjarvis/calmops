"""Exact deterministic aggregation for monotonic delta and cumulative sums."""

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
import math
from typing import Literal, TypeAlias

from app.detection.contracts import ReasonCode, WindowBounds, utc_datetime
from app.detection.windows import (
	MeasurementInterval,
	assess_coverage,
	select_relevant_measurements,
)


CounterValue: TypeAlias = int | float


@dataclass(frozen=True, slots=True)
class CounterSample:
	series_key: tuple[str, ...]
	time: datetime
	value: CounterValue
	temporality: Literal["delta", "cumulative"]
	start_time: datetime | None
	monotonic: bool = True

	def __post_init__(self) -> None:
		timestamp = utc_datetime(self.time)
		if isinstance(self.value, bool) or not isinstance(self.value, (int, float)):
			raise ValueError("counter values must be integers or floats")
		if isinstance(self.value, float) and not math.isfinite(self.value):
			raise ValueError("counter values must be finite")
		if self.value < 0:
			raise ValueError("monotonic counter values cannot be negative")
		if self.temporality not in {"delta", "cumulative"}:
			raise ValueError("unsupported counter temporality")
		start = (
			utc_datetime(self.start_time)
			if self.start_time is not None
			else None
		)
		if start is None:
			raise ValueError("counter samples require a known start time")
		if start >= timestamp:
			raise ValueError("counter start time must be before sample time")
		if not self.monotonic:
			raise ValueError("only monotonic counters are supported")
		object.__setattr__(self, "time", timestamp)
		object.__setattr__(self, "start_time", start)
		object.__setattr__(self, "series_key", tuple(self.series_key))


@dataclass(frozen=True, slots=True)
class CounterAggregate:
	value: CounterValue
	coverage: Fraction
	valid: bool
	reason_codes: tuple[ReasonCode, ...]


def _sum_values(values: list[CounterValue]) -> CounterValue:
	if all(type(value) is int for value in values):
		return sum(values)
	return math.fsum(float(value) for value in values)


def aggregate_counter(
	samples: tuple[CounterSample, ...],
	window: WindowBounds,
	*,
	expected_series_key: tuple[str, ...] | None = None,
) -> CounterAggregate:
	reasons: list[ReasonCode] = []
	samples = select_relevant_measurements(samples, window)
	if not samples:
		return CounterAggregate(
			value=0,
			coverage=Fraction(0),
			valid=False,
			reason_codes=(ReasonCode.MISSING_DATA,),
		)
	if any(
		left.time > right.time
		for left, right in zip(samples, samples[1:])
	):
		reasons.append(ReasonCode.OUT_OF_ORDER)
	unique: dict[tuple[tuple[str, ...], datetime], CounterSample] = {}
	for sample in samples:
		key = (sample.series_key, sample.time)
		prior = unique.get(key)
		if prior is not None:
			if prior == sample:
				if ReasonCode.DUPLICATE_SAMPLE not in reasons:
					reasons.append(ReasonCode.DUPLICATE_SAMPLE)
				continue
			return CounterAggregate(
				value=0,
				coverage=Fraction(0),
				valid=False,
				reason_codes=tuple(
					dict.fromkeys((*reasons, ReasonCode.CONFLICTING_SAMPLE))
				),
			)
		unique[key] = sample
	ordered = sorted(unique.values(), key=lambda sample: sample.time)
	series_keys = {sample.series_key for sample in ordered}
	temporalities = {sample.temporality for sample in ordered}
	if (
		len(series_keys) != 1
		or (expected_series_key is not None and series_keys != {expected_series_key})
		or len(temporalities) != 1
	):
		return CounterAggregate(
			value=0,
			coverage=Fraction(0),
			valid=False,
			reason_codes=tuple(
				dict.fromkeys((*reasons, ReasonCode.INCOMPATIBLE_SERIES))
			),
		)

	intervals: list[MeasurementInterval] = []
	values: list[CounterValue] = []
	temporality = ordered[0].temporality
	if temporality == "delta":
		for sample in ordered:
			assert sample.start_time is not None
			interval = WindowBounds(sample.start_time, sample.time)
			if interval.start < window.start or interval.end > window.end:
				reasons.append(ReasonCode.PARTIAL_INTERVAL)
				continue
			intervals.append(MeasurementInterval(interval, sample.series_key))
			values.append(sample.value)
	else:
		previous: CounterSample | None = None
		for sample in ordered:
			assert sample.start_time is not None
			if previous is None:
				if sample.start_time >= window.start and sample.time <= window.end:
					intervals.append(
						MeasurementInterval(
							WindowBounds(sample.start_time, sample.time),
							sample.series_key,
						)
					)
					values.append(sample.value)
				elif sample.time > window.start:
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
					values.append(sample.value)
				elif sample.time > window.start:
					reasons.append(ReasonCode.AMBIGUOUS_RESET)
				previous = sample
				continue
			if sample.value < previous.value:
				reasons.append(ReasonCode.AMBIGUOUS_RESET)
				previous = sample
				continue
			interval = WindowBounds(previous.time, sample.time)
			if interval.start < window.start or interval.end > window.end:
				if interval.start < window.end and interval.end > window.start:
					reasons.append(ReasonCode.PARTIAL_INTERVAL)
				previous = sample
				continue
			intervals.append(MeasurementInterval(interval, sample.series_key))
			values.append(sample.value - previous.value)
			previous = sample

	coverage_result = assess_coverage(window, tuple(intervals))
	if coverage_result.gaps:
		reasons.append(ReasonCode.GAP_DETECTED)
	if coverage_result.overlaps:
		reasons.append(ReasonCode.OVERLAPPING_INTERVALS)
	if coverage_result.incompatible_series:
		reasons.append(ReasonCode.INCOMPATIBLE_SERIES)
	invalid_flags = {
		ReasonCode.CONFLICTING_SAMPLE,
		ReasonCode.INCOMPATIBLE_SERIES,
		ReasonCode.OVERLAPPING_INTERVALS,
		ReasonCode.AMBIGUOUS_RESET,
	}
	ordered_measurements = sorted(
		zip(intervals, values, strict=True),
		key=lambda item: (item[0].bounds.start, item[0].bounds.end),
	)
	non_overlapping_values: list[CounterValue] = []
	covered_until: datetime | None = None
	for interval, value in ordered_measurements:
		if covered_until is not None and interval.bounds.start < covered_until:
			continue
		non_overlapping_values.append(value)
		covered_until = interval.bounds.end

	return CounterAggregate(
		value=_sum_values(non_overlapping_values),
		coverage=coverage_result.coverage,
		valid=not invalid_flags.intersection(reasons),
		reason_codes=tuple(dict.fromkeys(reasons)),
	)
