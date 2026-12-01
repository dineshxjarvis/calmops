"""Deterministic event-time windows, lateness and coverage calculations."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from fractions import Fraction
from typing import Generic, Protocol, TypeVar

from app.detection.contracts import (
	DataQuality,
	ReasonCode,
	WindowBounds,
	utc_datetime,
)


DEFAULT_WATERMARK_DELAY = timedelta(seconds=120)
DEFAULT_EVALUATION_INTERVAL = timedelta(seconds=60)
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


@dataclass(frozen=True, slots=True)
class WindowPlan:
	evaluated_at: datetime
	watermark: datetime
	window: WindowBounds
	watermark_delay: timedelta
	evaluation_interval: timedelta


def build_window_plan(
	evaluated_at: datetime,
	duration: timedelta,
	*,
	watermark_delay: timedelta = DEFAULT_WATERMARK_DELAY,
	evaluation_interval: timedelta = DEFAULT_EVALUATION_INTERVAL,
) -> WindowPlan:
	evaluation = utc_datetime(evaluated_at)
	if duration <= timedelta(0):
		raise ValueError("window duration must be positive")
	if watermark_delay < timedelta(0):
		raise ValueError("watermark delay cannot be negative")
	if evaluation_interval <= timedelta(0):
		raise ValueError("evaluation interval must be positive")
	candidate = evaluation - watermark_delay
	elapsed = candidate - _EPOCH
	interval_microseconds = _duration_microseconds(evaluation_interval)
	elapsed_microseconds = _duration_microseconds(elapsed)
	aligned_microseconds = (
		elapsed_microseconds // interval_microseconds
	) * interval_microseconds
	watermark = _EPOCH + timedelta(microseconds=aligned_microseconds)
	return WindowPlan(
		evaluated_at=evaluation,
		watermark=watermark,
		window=WindowBounds(watermark - duration, watermark),
		watermark_delay=watermark_delay,
		evaluation_interval=evaluation_interval,
	)


def _duration_microseconds(value: timedelta) -> int:
	return (
		(value.days * 86_400 + value.seconds) * 1_000_000
		+ value.microseconds
	)


class Lateness(StrEnum):
	ON_TIME = "on_time"
	LATE = "late"


def classify_lateness(
	event_time: datetime,
	received_at: datetime,
	*,
	allowed_lateness: timedelta = DEFAULT_WATERMARK_DELAY,
) -> Lateness:
	if allowed_lateness < timedelta(0):
		raise ValueError("allowed lateness cannot be negative")
	return (
		Lateness.LATE
		if utc_datetime(event_time) < utc_datetime(received_at) - allowed_lateness
		else Lateness.ON_TIME
	)


T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class TimedObservation(Generic[T]):
	event_time: datetime
	received_at: datetime
	value: T


@dataclass(frozen=True, slots=True)
class WindowSelection(Generic[T]):
	included: tuple[TimedObservation[T], ...]
	excluded: tuple[TimedObservation[T], ...]
	late_count: int


def select_window(
	observations: tuple[TimedObservation[T], ...],
	window: WindowBounds,
	*,
	allowed_lateness: timedelta = DEFAULT_WATERMARK_DELAY,
) -> WindowSelection[T]:
	included: list[TimedObservation[T]] = []
	excluded: list[TimedObservation[T]] = []
	late_count = 0
	for observation in observations:
		if window.contains(observation.event_time):
			included.append(observation)
			if classify_lateness(
				observation.event_time,
				observation.received_at,
				allowed_lateness=allowed_lateness,
			) == Lateness.LATE:
				late_count += 1
		else:
			excluded.append(observation)
	return WindowSelection(tuple(included), tuple(excluded), late_count)


@dataclass(frozen=True, slots=True)
class MeasurementInterval:
	bounds: WindowBounds
	series_key: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CoverageAssessment:
	coverage: Fraction
	gaps: tuple[WindowBounds, ...]
	overlaps: tuple[WindowBounds, ...]
	incompatible_series: bool

	@property
	def quality(self) -> DataQuality:
		flags: list[ReasonCode] = []
		if self.gaps:
			flags.append(ReasonCode.GAP_DETECTED)
		if self.overlaps:
			flags.append(ReasonCode.OVERLAPPING_INTERVALS)
		if self.incompatible_series:
			flags.append(ReasonCode.INCOMPATIBLE_SERIES)
		return DataQuality(coverage=self.coverage, flags=tuple(flags))


def assess_coverage(
	window: WindowBounds,
	intervals: tuple[MeasurementInterval, ...],
) -> CoverageAssessment:
	series_keys: set[tuple[str, ...]] = set()
	clipped: list[tuple[datetime, datetime]] = []
	for interval in intervals:
		start = max(interval.bounds.start, window.start)
		end = min(interval.bounds.end, window.end)
		if start < end:
			series_keys.add(interval.series_key)
			clipped.append((start, end))
	clipped.sort()
	union: list[tuple[datetime, datetime]] = []
	overlaps: list[WindowBounds] = []
	for start, end in clipped:
		if not union or start > union[-1][1]:
			union.append((start, end))
			continue
		previous_start, previous_end = union[-1]
		if start < previous_end:
			overlaps.append(WindowBounds(start, min(end, previous_end)))
		union[-1] = (previous_start, max(previous_end, end))
	gaps: list[WindowBounds] = []
	cursor = window.start
	for start, end in union:
		if cursor < start:
			gaps.append(WindowBounds(cursor, start))
		cursor = max(cursor, end)
	if cursor < window.end:
		gaps.append(WindowBounds(cursor, window.end))
	covered = sum(
		(_duration_microseconds(end - start) for start, end in union),
		0,
	)
	total = _duration_microseconds(window.end - window.start)
	coverage = Fraction(covered, total)
	return CoverageAssessment(
		coverage=coverage,
		gaps=tuple(gaps),
		overlaps=tuple(overlaps),
		incompatible_series=len(series_keys) > 1,
	)


class MeasurementSample(Protocol):
	series_key: tuple[str, ...]
	time: datetime
	start_time: datetime
	temporality: str


MeasurementT = TypeVar("MeasurementT", bound=MeasurementSample)


def select_relevant_measurements(
	samples: tuple[MeasurementT, ...],
	window: WindowBounds,
) -> tuple[MeasurementT, ...]:
	"""Keep overlapping deltas and in-window cumulative points with one anchor."""
	selected_indices: set[int] = set()
	cumulative_series: set[tuple[str, ...]] = set()

	for index, sample in enumerate(samples):
		if sample.temporality == "delta":
			if sample.start_time < window.end and sample.time > window.start:
				selected_indices.add(index)
		elif window.start <= sample.time <= window.end:
			selected_indices.add(index)
			cumulative_series.add(sample.series_key)

	for series_key in cumulative_series:
		predecessors = [
			(index, sample)
			for index, sample in enumerate(samples)
			if sample.temporality == "cumulative"
			and sample.series_key == series_key
			and sample.time < window.start
		]
		if predecessors:
			latest_time = max(sample.time for _, sample in predecessors)
			selected_indices.update(
				index
				for index, sample in predecessors
				if sample.time == latest_time
			)

	return tuple(
		sample
		for index, sample in enumerate(samples)
		if index in selected_indices
	)
