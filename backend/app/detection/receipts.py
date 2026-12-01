"""Canonical immutable decision receipts and deterministic replay hashes."""

from dataclasses import dataclass, fields, is_dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import Enum
from fractions import Fraction
import hashlib
import json
import math
from typing import Any
from uuid import UUID

from app.detection.contracts import (
	DataQuality,
	DetectionDecision,
	DetectionStatus,
	NamedValue,
	ReasonCode,
	Severity,
	WindowBounds,
	utc_datetime,
)


RECEIPT_CANONICALIZATION_VERSION = "1"


@dataclass(frozen=True, slots=True)
class DetectionReceipt:
	rule_id: str
	rule_version: str
	rule_configuration_hash: str
	rule_configuration_canonical_json: str
	algorithm_name: str
	algorithm_version: str
	canonicalization_version: str
	evaluated_at: datetime
	watermark: datetime
	windows: tuple[WindowBounds, ...]
	input_aggregates: tuple[NamedValue, ...]
	relevant_state: tuple[NamedValue, ...]
	data_quality: DataQuality
	thresholds: tuple[NamedValue, ...]
	observed: tuple[NamedValue, ...]
	decision: DetectionStatus
	severity: Severity | None
	reason_codes: tuple[ReasonCode, ...]
	supporting_event_references: tuple[str, ...] = ()

	def __post_init__(self) -> None:
		if len(self.rule_configuration_hash) != 64:
			raise ValueError("rule configuration hash must be SHA-256 hex")
		if any(char not in "0123456789abcdef" for char in self.rule_configuration_hash):
			raise ValueError("rule configuration hash must be lowercase hex")
		configuration_bytes = self.rule_configuration_canonical_json.encode("utf-8")
		expected_hash = hashlib.sha256(
			self.canonicalization_version.encode("ascii")
			+ b"\x00"
			+ configuration_bytes
		).hexdigest()
		if expected_hash != self.rule_configuration_hash:
			raise ValueError("rule configuration does not match its digest")
		parsed_configuration = json.loads(self.rule_configuration_canonical_json)
		canonical_configuration = json.dumps(
			parsed_configuration,
			sort_keys=True,
			separators=(",", ":"),
			ensure_ascii=False,
			allow_nan=False,
		)
		if canonical_configuration != self.rule_configuration_canonical_json:
			raise ValueError("rule configuration JSON must be canonical")
		object.__setattr__(self, "evaluated_at", utc_datetime(self.evaluated_at))
		object.__setattr__(self, "watermark", utc_datetime(self.watermark))
		if self.watermark > self.evaluated_at:
			raise ValueError("receipt watermark cannot be after evaluation time")
		for name in (
			"windows",
		):
			object.__setattr__(self, name, tuple(getattr(self, name)))
		for name in (
			"input_aggregates",
			"relevant_state",
			"thresholds",
			"observed",
		):
			values = tuple(getattr(self, name))
			object.__setattr__(
				self,
				name,
				tuple(
					sorted(
						values,
						key=lambda item: (
							item.name,
							canonical_receipt_bytes(item.value),
						),
					)
				),
			)
		object.__setattr__(
			self,
			"windows",
			tuple(sorted(self.windows, key=lambda window: (window.start, window.end))),
		)
		object.__setattr__(
			self,
			"data_quality",
			DataQuality(
				coverage=self.data_quality.coverage,
				flags=tuple(
					sorted(self.data_quality.flags, key=lambda item: item.value)
				),
				late_events=self.data_quality.late_events,
				excluded_events=self.data_quality.excluded_events,
			),
		)
		object.__setattr__(
			self,
			"reason_codes",
			tuple(sorted(set(self.reason_codes), key=lambda item: item.value)),
		)
		object.__setattr__(
			self,
			"supporting_event_references",
			tuple(sorted(set(self.supporting_event_references))),
		)


def _canonical_value(value: Any) -> Any:
	if isinstance(value, datetime):
		return (
			utc_datetime(value)
			.isoformat(timespec="microseconds")
			.replace("+00:00", "Z")
		)
	if isinstance(value, timedelta):
		microseconds = (
			(value.days * 86_400 + value.seconds) * 1_000_000
			+ value.microseconds
		)
		return {"timedelta_microseconds": microseconds}
	if isinstance(value, Enum):
		return value.value
	if isinstance(value, Fraction):
		return {
			"denominator": value.denominator,
			"numerator": value.numerator,
		}
	if isinstance(value, Decimal):
		if not value.is_finite():
			raise ValueError("receipt cannot contain non-finite decimals")
		return {"decimal": str(value)}
	if isinstance(value, UUID):
		return str(value)
	if isinstance(value, float):
		if not math.isfinite(value):
			raise ValueError("receipt cannot contain NaN or Infinity")
		return value
	if is_dataclass(value) and not isinstance(value, type):
		return {
			field.name: _canonical_value(getattr(value, field.name))
			for field in fields(value)
		}
	if isinstance(value, dict):
		if not all(isinstance(key, str) for key in value):
			raise TypeError("receipt object keys must be strings")
		return {
			key: _canonical_value(child)
			for key, child in value.items()
		}
	if isinstance(value, (tuple, list)):
		return [_canonical_value(child) for child in value]
	if value is None or isinstance(value, (str, int, bool)):
		return value
	raise TypeError(f"unsupported receipt value: {type(value).__name__}")


def canonical_receipt_bytes(value: Any) -> bytes:
	serialized = json.dumps(
		_canonical_value(value),
		sort_keys=True,
		separators=(",", ":"),
		ensure_ascii=False,
		allow_nan=False,
	)
	return serialized.encode("utf-8", errors="strict")


def rule_configuration_digest(configuration: Any) -> str:
	return hashlib.sha256(
		RECEIPT_CANONICALIZATION_VERSION.encode("ascii")
		+ b"\x00"
		+ canonical_receipt_bytes(configuration)
	).hexdigest()


def make_detection_receipt(
	decision: DetectionDecision,
	rule_configuration: Any,
	*,
	input_aggregates: tuple[NamedValue, ...] = (),
	relevant_state: tuple[NamedValue, ...] = (),
	supporting_event_references: tuple[str, ...] = (),
) -> DetectionReceipt:
	configuration_json = canonical_receipt_bytes(rule_configuration).decode(
		"utf-8",
		errors="strict",
	)
	return DetectionReceipt(
		rule_id=decision.rule.rule_id,
		rule_version=decision.rule.version,
		rule_configuration_hash=rule_configuration_digest(
			rule_configuration
		),
		rule_configuration_canonical_json=configuration_json,
		algorithm_name=decision.algorithm.name,
		algorithm_version=decision.algorithm.version,
		canonicalization_version=RECEIPT_CANONICALIZATION_VERSION,
		evaluated_at=decision.evaluated_at,
		watermark=decision.watermark,
		windows=decision.windows,
		input_aggregates=tuple(input_aggregates),
		relevant_state=tuple(relevant_state),
		data_quality=decision.quality,
		thresholds=decision.thresholds,
		observed=decision.observed,
		decision=decision.status,
		severity=decision.severity,
		reason_codes=decision.reason_codes,
		supporting_event_references=tuple(supporting_event_references),
	)


def detection_receipt_digest(receipt: DetectionReceipt) -> str:
	return hashlib.sha256(
		receipt.canonicalization_version.encode("ascii")
		+ b"\x00"
		+ canonical_receipt_bytes(receipt)
	).hexdigest()
