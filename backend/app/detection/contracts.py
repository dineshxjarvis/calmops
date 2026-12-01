"""Immutable typed contracts shared by pure detection algorithms."""

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
import math


def utc_datetime(value: datetime) -> datetime:
	if value.utcoffset() is None:
		raise ValueError("timestamps must be timezone-aware")
	return value.astimezone(timezone.utc)


class DetectionStatus(StrEnum):
	FIRING = "firing"
	HEALTHY = "healthy"
	UNKNOWN = "unknown"
	SUPPRESSED = "suppressed"


class Severity(StrEnum):
	LOW = "low"
	MEDIUM = "medium"
	HIGH = "high"
	CRITICAL = "critical"

	@property
	def rank(self) -> int:
		return {
			Severity.LOW: 1,
			Severity.MEDIUM: 2,
			Severity.HIGH: 3,
			Severity.CRITICAL: 4,
		}[self]


class ReasonCode(StrEnum):
	THRESHOLD_MET = "threshold_met"
	THRESHOLD_NOT_MET = "threshold_not_met"
	MISSING_DATA = "missing_data"
	ZERO_TRAFFIC = "zero_traffic"
	INSUFFICIENT_COVERAGE = "insufficient_coverage"
	INVALID_COUNTS = "invalid_counts"
	INVALID_DATA = "invalid_data"
	GAP_DETECTED = "gap_detected"
	OVERLAPPING_INTERVALS = "overlapping_intervals"
	INCOMPATIBLE_SERIES = "incompatible_series"
	DUPLICATE_SAMPLE = "duplicate_sample"
	CONFLICTING_SAMPLE = "conflicting_sample"
	OUT_OF_ORDER = "out_of_order"
	LATE_EVENT = "late_event"
	RESET_DETECTED = "reset_detected"
	AMBIGUOUS_RESET = "ambiguous_reset"
	PARTIAL_INTERVAL = "partial_interval"
	MISSING_BOUNDARY = "missing_exact_boundary"
	INCOMPATIBLE_BUCKET_LAYOUT = "incompatible_bucket_layout"
	TELEMETRY_UNAVAILABLE = "telemetry_unavailable"
	PIPELINE_DEGRADED = "pipeline_degraded"
	STARTUP_GRACE = "startup_grace"
	INSUFFICIENT_RECOVERY = "insufficient_recovery"
	HEARTBEAT_ABSENT = "heartbeat_absent"
	LOG_BURST = "log_burst"
	NO_ELIGIBLE_REQUESTS = "no_eligible_requests"
	INSUFFICIENT_MINIMUM = "below_minimum_requests"
	NOT_CONFIGURED = "not_configured"
	DISABLED = "disabled"
	STALE_EVALUATION = "stale_evaluation"


@dataclass(frozen=True, slots=True)
class RuleIdentity:
	rule_id: str
	version: str

	def __post_init__(self) -> None:
		if not self.rule_id.strip() or not self.version.strip():
			raise ValueError("rule ID and version are required")


@dataclass(frozen=True, slots=True)
class AlgorithmIdentity:
	name: str
	version: str

	def __post_init__(self) -> None:
		if not self.name.strip() or not self.version.strip():
			raise ValueError("algorithm name and version are required")


@dataclass(frozen=True, slots=True)
class WindowBounds:
	start: datetime
	end: datetime

	def __post_init__(self) -> None:
		start = utc_datetime(self.start)
		end = utc_datetime(self.end)
		if start >= end:
			raise ValueError("window start must be before end")
		object.__setattr__(self, "start", start)
		object.__setattr__(self, "end", end)

	def contains(self, timestamp: datetime) -> bool:
		value = utc_datetime(timestamp)
		return self.start <= value < self.end

	@property
	def duration_seconds(self) -> Fraction:
		delta = self.end - self.start
		microseconds = (
			(delta.days * 86_400 + delta.seconds) * 1_000_000
			+ delta.microseconds
		)
		return Fraction(microseconds, 1_000_000)


@dataclass(frozen=True, slots=True)
class DataQuality:
	coverage: Fraction = Fraction(1, 1)
	flags: tuple[ReasonCode, ...] = ()
	late_events: int = 0
	excluded_events: int = 0

	def __post_init__(self) -> None:
		if isinstance(self.coverage, (int, float)) and not isinstance(
			self.coverage, bool
		):
			object.__setattr__(self, "coverage", Fraction(str(self.coverage)))
		if not 0 <= self.coverage <= 1:
			raise ValueError("coverage must be between zero and one")
		if self.late_events < 0 or self.excluded_events < 0:
			raise ValueError("quality counts cannot be negative")
		object.__setattr__(self, "flags", tuple(dict.fromkeys(self.flags)))


@dataclass(frozen=True, slots=True)
class NamedValue:
	name: str
	value: int | float | Fraction | str | bool | None

	def __post_init__(self) -> None:
		if not self.name.strip():
			raise ValueError("value name is required")
		if isinstance(self.value, float) and not math.isfinite(self.value):
			raise ValueError("observed values must be finite")
		if isinstance(self.value, Decimal) and not self.value.is_finite():
			raise ValueError("observed values must be finite")
		if self.value is not None and not isinstance(
			self.value,
			(int, float, Fraction, Decimal, str, bool),
		):
			raise TypeError("named values must be typed scalar values")


@dataclass(frozen=True, slots=True)
class DetectionDecision:
	rule: RuleIdentity
	algorithm: AlgorithmIdentity
	evaluated_at: datetime
	watermark: datetime
	windows: tuple[WindowBounds, ...]
	status: DetectionStatus
	severity: Severity | None
	reason_codes: tuple[ReasonCode, ...]
	quality: DataQuality
	thresholds: tuple[NamedValue, ...] = ()
	observed: tuple[NamedValue, ...] = ()

	def __post_init__(self) -> None:
		evaluated_at = utc_datetime(self.evaluated_at)
		watermark = utc_datetime(self.watermark)
		if watermark > evaluated_at:
			raise ValueError("watermark cannot be after evaluation time")
		if self.status == DetectionStatus.FIRING and self.severity is None:
			raise ValueError("firing decisions require a severity")
		if self.status != DetectionStatus.FIRING and self.severity is not None:
			raise ValueError("only firing decisions may have a severity")
		object.__setattr__(self, "evaluated_at", evaluated_at)
		object.__setattr__(self, "watermark", watermark)
		object.__setattr__(self, "windows", tuple(self.windows))
		object.__setattr__(
			self,
			"reason_codes",
			tuple(dict.fromkeys(self.reason_codes)),
		)
		object.__setattr__(self, "thresholds", tuple(self.thresholds))
		object.__setattr__(self, "observed", tuple(self.observed))


DEFAULT_RULE = RuleIdentity("unspecified", "1")
DEFAULT_ALGORITHM = AlgorithmIdentity("deterministic", "1")
