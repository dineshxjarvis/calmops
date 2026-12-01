"""Deterministic bounded signature and sustained error-log burst detection."""

from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import re
from uuid import UUID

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
	utc_datetime,
)
from app.detection.windows import (
	DEFAULT_EVALUATION_INTERVAL,
	DEFAULT_WATERMARK_DELAY,
	build_window_plan,
)


SIGNATURE_POLICY_VERSION = "1"
MAX_LOG_INPUT_CHARACTERS = 16_384
MAX_SIGNATURE_CHARACTERS = 512
MAX_SIGNATURE_CARDINALITY = 10_000
MAX_LOG_RECORDS_PER_EVALUATION = 50_000
MAX_SUPPORTING_EVENT_REFERENCES = 100
_UUID_PATTERN = re.compile(
	r"\b[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-"
	r"[89ab][0-9a-f]{3}-[0-9a-f]{12}\b",
	re.IGNORECASE | re.ASCII,
)
_LONG_HEX_PATTERN = re.compile(r"\b[0-9a-f]{16,}\b", re.IGNORECASE | re.ASCII)
_NUMERIC_ID_PATTERN = re.compile(r"\b\d{4,}\b", re.ASCII)
_WHITESPACE_PATTERN = re.compile(r"\s+", re.ASCII)


def normalize_error_signature(message: str) -> str:
	if len(message) > MAX_LOG_INPUT_CHARACTERS:
		raise ValueError("log message exceeds signature input limit")
	normalized = _UUID_PATTERN.sub("{uuid}", message)
	normalized = _LONG_HEX_PATTERN.sub("{hex}", normalized)
	normalized = _NUMERIC_ID_PATTERN.sub("{number}", normalized)
	normalized = _WHITESPACE_PATTERN.sub(" ", normalized).strip().casefold()
	if not normalized:
		raise ValueError("log signature cannot be empty")
	if len(normalized) > MAX_SIGNATURE_CHARACTERS:
		digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
		normalized = (
			normalized[: MAX_SIGNATURE_CHARACTERS - len(digest) - 1]
			+ "#"
			+ digest
		)
	return normalized


@dataclass(frozen=True, slots=True)
class LogGroupIdentity:
	service_id: UUID
	tenant_id: UUID
	environment: str

	def __post_init__(self) -> None:
		if not self.environment.strip():
			raise ValueError("environment is required")


@dataclass(frozen=True, slots=True)
class ErrorLogRecord:
	identity: LogGroupIdentity
	event_time: datetime
	severity_number: int
	body: str
	event_id: str | None = None

	def __post_init__(self) -> None:
		object.__setattr__(self, "event_time", utc_datetime(self.event_time))
		if not 0 <= self.severity_number <= 24:
			raise ValueError("severity number must be from zero to 24")
		if len(self.body) > MAX_LOG_INPUT_CHARACTERS:
			raise ValueError("log message exceeds signature input limit")
		if not self.body.strip():
			raise ValueError("log message cannot be empty")
		if self.event_id is not None and (
			not self.event_id.strip() or len(self.event_id) > 128
		):
			raise ValueError("log event ID must be non-empty and at most 128 characters")


@dataclass(frozen=True, slots=True)
class LogObservationWindow:
	window: WindowBounds
	records: tuple[ErrorLogRecord, ...]
	available: bool

	def __post_init__(self) -> None:
		object.__setattr__(self, "records", tuple(self.records))


@dataclass(frozen=True, slots=True)
class SignatureBurstResult:
	signature: str
	counts_by_window: tuple[int, ...]
	status: DetectionStatus
	reason_codes: tuple[ReasonCode, ...]
	supporting_event_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class LogBurstResult:
	decision: DetectionDecision
	signatures: tuple[SignatureBurstResult, ...]


def evaluate_log_burst(
	identity: LogGroupIdentity,
	windows: tuple[LogObservationWindow, ...],
	evaluated_at: datetime,
	watermark: datetime,
	*,
	minimum_count: int = 5,
	sustained_windows: int = 2,
	severity: Severity = Severity.MEDIUM,
	max_signature_cardinality: int = MAX_SIGNATURE_CARDINALITY,
	max_records: int = MAX_LOG_RECORDS_PER_EVALUATION,
	max_supporting_event_references: int = MAX_SUPPORTING_EVENT_REFERENCES,
	window_duration: timedelta = timedelta(minutes=1),
	evaluation_interval: timedelta = DEFAULT_EVALUATION_INTERVAL,
	watermark_delay: timedelta = DEFAULT_WATERMARK_DELAY,
	rule: RuleIdentity | None = None,
	algorithm: AlgorithmIdentity | None = None,
) -> LogBurstResult:
	if minimum_count < 1 or sustained_windows < 1:
		raise ValueError("count and sustained-window thresholds must be positive")
	if max_signature_cardinality < 1:
		raise ValueError("signature cardinality limit must be positive")
	if max_records < 1 or max_supporting_event_references < 1:
		raise ValueError("log record and supporting-reference limits must be positive")
	if window_duration <= timedelta(0):
		raise ValueError("log window duration must be positive")
	evaluation = utc_datetime(evaluated_at)
	watermark_time = utc_datetime(watermark)
	plan = build_window_plan(
		evaluation,
		window_duration,
		watermark_delay=watermark_delay,
		evaluation_interval=evaluation_interval,
	)
	active_rule = rule or RuleIdentity("log-error-burst", "1")
	active_algorithm = algorithm or AlgorithmIdentity(
		"normalized-error-frequency",
		SIGNATURE_POLICY_VERSION,
	)
	ordered_windows = tuple(sorted(windows, key=lambda item: item.window.start))
	reasons: list[ReasonCode] = []
	if len(ordered_windows) < sustained_windows:
		reasons.append(ReasonCode.MISSING_DATA)
	selected_windows = ordered_windows[-sustained_windows:]
	window_bounds = tuple(item.window for item in selected_windows)
	if watermark_time != plan.watermark:
		reasons.append(ReasonCode.STALE_EVALUATION)
	for index, item in enumerate(selected_windows):
		expected_end = plan.watermark - evaluation_interval * (
			sustained_windows - index - 1
		)
		expected = WindowBounds(expected_end - window_duration, expected_end)
		if item.window != expected:
			reasons.append(ReasonCode.STALE_EVALUATION)
	if any(not item.available for item in selected_windows):
		reasons.append(ReasonCode.TELEMETRY_UNAVAILABLE)
	if sum(len(item.records) for item in selected_windows) > max_records:
		reasons.append(ReasonCode.INVALID_DATA)

	records_by_window: list[dict[str, ErrorLogRecord]] = [
		{} for _ in selected_windows
	]
	records_by_id: dict[str, ErrorLogRecord] = {}
	conflicting_ids: set[str] = set()
	if ReasonCode.INVALID_DATA not in reasons:
		for window_index, item in enumerate(selected_windows):
			for record in item.records:
				if (
					record.identity != identity
					or not item.window.contains(record.event_time)
				):
					continue
				if record.event_id is None:
					reasons.append(ReasonCode.INVALID_DATA)
					continue
				prior = records_by_id.get(record.event_id)
				if prior is not None and prior != record:
					conflicting_ids.add(record.event_id)
					reasons.append(ReasonCode.CONFLICTING_SAMPLE)
					continue
				records_by_id[record.event_id] = record
				records_by_window[window_index].setdefault(
					record.event_id,
					record,
				)
	for conflicting_id in conflicting_ids:
		for window_records in records_by_window:
			window_records.pop(conflicting_id, None)

	counts: list[dict[str, int]] = []
	event_ids: dict[str, set[str]] = {}
	seen_signatures: set[str] = set()
	cardinality_exceeded = False
	for window_records in records_by_window:
		window_counts: dict[str, int] = {}
		for record in window_records.values():
			if record.severity_number < 17:
				continue
			signature = normalize_error_signature(record.body)
			if (
				signature not in seen_signatures
				and len(seen_signatures) >= max_signature_cardinality
			):
				reasons.append(ReasonCode.INVALID_DATA)
				cardinality_exceeded = True
				break
			seen_signatures.add(signature)
			window_counts[signature] = window_counts.get(signature, 0) + 1
			event_ids.setdefault(signature, set()).add(record.event_id or "")
		counts.append(window_counts)
		if cardinality_exceeded:
			break
	signatures = [] if cardinality_exceeded else sorted(seen_signatures)
	ordered_reasons = tuple(
		sorted(set(reasons), key=lambda reason: reason.value)
	)
	result_items: list[SignatureBurstResult] = []
	for signature in signatures:
		window_counts = tuple(item.get(signature, 0) for item in counts)
		firing = (
			not ordered_reasons
			and len(window_counts) == sustained_windows
			and all(count >= minimum_count for count in window_counts)
		)
		result_items.append(
			SignatureBurstResult(
				signature=signature,
				counts_by_window=window_counts,
				status=(
					DetectionStatus.UNKNOWN
					if ordered_reasons
					else DetectionStatus.FIRING
					if firing
					else DetectionStatus.HEALTHY
				),
				reason_codes=(
					ordered_reasons
					if ordered_reasons
					else
					(ReasonCode.LOG_BURST,)
					if firing
					else (ReasonCode.THRESHOLD_NOT_MET,)
				),
				supporting_event_ids=tuple(
					sorted(event_ids.get(signature, set()))[
						: max_supporting_event_references
					]
				),
			)
		)
	firing_signatures = [
		item for item in result_items if item.status == DetectionStatus.FIRING
	]
	if ordered_reasons:
		status = DetectionStatus.UNKNOWN
		active_severity = None
		reason_codes = ordered_reasons
	elif firing_signatures:
		status = DetectionStatus.FIRING
		active_severity = severity
		reason_codes = (ReasonCode.LOG_BURST,)
	else:
		status = DetectionStatus.HEALTHY
		active_severity = None
		reason_codes = (ReasonCode.THRESHOLD_NOT_MET,)
	total_records = sum(sum(window.values()) for window in counts)
	decision = DetectionDecision(
		rule=active_rule,
		algorithm=active_algorithm,
		evaluated_at=evaluation,
		watermark=watermark,
		windows=window_bounds,
		status=status,
		severity=active_severity,
		reason_codes=reason_codes,
		quality=DataQuality(
			coverage=1 if selected_windows and not ordered_reasons else 0,
			flags=ordered_reasons,
		),
		thresholds=(
			NamedValue("minimum_count_per_window", minimum_count),
			NamedValue("sustained_windows", sustained_windows),
			NamedValue("signature_policy_version", SIGNATURE_POLICY_VERSION),
			NamedValue("max_signature_cardinality", max_signature_cardinality),
		),
		observed=(
			NamedValue("eligible_error_logs", total_records),
			NamedValue("signature_count", len(signatures)),
		),
	)
	return LogBurstResult(decision, tuple(result_items))
