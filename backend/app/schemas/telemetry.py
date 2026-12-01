"""Strict, versioned producer contracts for custom JSON telemetry.

The HTTP transport must enforce MAX_REQUEST_BODY_BYTES before JSON parsing;
these models can only limit the decoded event count and fields.
"""

import math
import re
from bisect import bisect_left
from datetime import datetime, timezone
from typing import Annotated, Any, Literal, TypeAlias
from uuid import UUID

from pydantic import (
	BaseModel,
	AfterValidator,
	BeforeValidator,
	ConfigDict,
	Field,
	FiniteFloat,
	JsonValue,
	StrictBool,
	StrictInt,
	StringConstraints,
	ValidationInfo,
	field_validator,
	model_validator,
)


CONTRACT_VERSION = "1.0"
MAX_EVENTS_PER_BATCH = 500
MAX_REQUEST_BODY_BYTES = 1_048_576
MAX_ATTRIBUTES = 32
MAX_NORMALIZED_RESOURCE_ATTRIBUTES = 32
MAX_FUTURE_TIMESTAMP_SKEW_SECONDS = 60
MAX_LOG_BODY_CHARACTERS = 16_384
INT64_MIN = -(2**63)
INT64_MAX = 2**63 - 1

_RFC3339_TIMESTAMP = re.compile(
	r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}"
	r"(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$",
	re.ASCII,
)
_SENSITIVE_ATTRIBUTE_NAME = re.compile(
	r"(?:password|passwd|secret|token|credential|api[_-]?key|private[_-]?key)",
	re.IGNORECASE | re.ASCII,
)
_SENSITIVE_VALUE_PATTERNS = (
	re.compile(
		r"\b(?:password|passwd|secret|token|access[_ -]?token|api[_ -]?key)"
		r"\s*[:=]",
		re.IGNORECASE | re.ASCII,
	),
	re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]+=*", re.IGNORECASE | re.ASCII),
	re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----", re.ASCII),
	re.compile(r"(?:^|\n)[A-Z_][A-Z0-9_]*=", re.ASCII),
)

AttributeKey = Annotated[
	str,
	StringConstraints(min_length=1, max_length=128),
]
AttributeString = Annotated[
	str,
	StringConstraints(max_length=256),
]
AttributeInteger = Annotated[
	StrictInt,
	Field(ge=INT64_MIN, le=INT64_MAX),
]
SumInteger = Annotated[
	StrictInt,
	Field(ge=INT64_MIN, le=INT64_MAX),
]


def _validate_attribute_scalar(value: object) -> object:
	if isinstance(value, bool):
		return value
	if isinstance(value, int):
		if value < INT64_MIN or value > INT64_MAX:
			raise ValueError("integer attributes must fit signed 64-bit bounds")
		return value
	if isinstance(value, float):
		if not math.isfinite(value):
			raise ValueError("numeric attributes must be finite")
		return value
	if isinstance(value, str):
		if len(value) > 256:
			raise ValueError("string attributes must not exceed 256 characters")
		return value
	raise ValueError("attributes must be scalar strings, booleans or numbers")


AttributeValue: TypeAlias = Annotated[
	AttributeString | StrictBool | AttributeInteger | FiniteFloat,
	BeforeValidator(_validate_attribute_scalar),
]


def _validate_sum_number(value: object) -> object:
	if isinstance(value, bool):
		raise ValueError("sum values must be integers or finite floats")
	if isinstance(value, int):
		if value < INT64_MIN or value > INT64_MAX:
			raise ValueError("integer sum values must fit signed 64-bit bounds")
		return value
	if isinstance(value, float) and math.isfinite(value):
		return value
	raise ValueError("sum values must be integers or finite floats")


SumValue: TypeAlias = Annotated[
	SumInteger | FiniteFloat,
	BeforeValidator(_validate_sum_number),
]


def _validate_attributes_map(
	value: dict[AttributeKey, AttributeValue],
) -> dict[AttributeKey, AttributeValue]:
	if any(not key.strip() for key in value):
		raise ValueError("attribute keys cannot be blank")
	if {"service_id", "tenant_id", "environment"}.intersection(value):
		raise ValueError(
			"service_id, tenant_id and environment must come from authenticated context"
		)
	return value


_RESOURCE_IDENTITY_ATTRIBUTES = frozenset(
	{
		"service.name",
		"deployment.environment.name",
		"tenant.id",
	}
)


def _validate_non_resource_identity_attributes(
	value: dict[AttributeKey, AttributeValue],
) -> dict[AttributeKey, AttributeValue]:
	if _RESOURCE_IDENTITY_ATTRIBUTES.intersection(value):
		raise ValueError(
			"trusted identity attributes may only appear in resource_attributes"
		)
	return value


Attributes = Annotated[
	dict[AttributeKey, AttributeValue],
	Field(max_length=MAX_ATTRIBUTES),
	AfterValidator(_validate_attributes_map),
]

IdempotencyKey = Annotated[
	str,
	StringConstraints(
		min_length=1,
		max_length=128,
		pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$",
	),
]
NonBlankText = Annotated[
	str,
	StringConstraints(min_length=1, max_length=256),
]
MetricName = Annotated[
	str,
	StringConstraints(min_length=1, max_length=256),
]
MetricUnit = Annotated[
	str,
	StringConstraints(min_length=1, max_length=64),
]
SafeVersion = Annotated[
	str,
	StringConstraints(min_length=1, max_length=128),
]
NonNegativeInt64 = Annotated[
	StrictInt,
	Field(ge=0, le=INT64_MAX),
]

CONFIGURATION_METADATA_ALLOWLIST = frozenset(
	{
		"actor",
		"change_ticket",
		"cluster",
		"deployment_id",
		"namespace",
		"region",
		"repository",
		"rollout_id",
		"source",
		"team",
	}
)

SEVERITY_TEXT_RANGES: dict[str, tuple[int, int]] = {
	"TRACE": (1, 4),
	"DEBUG": (5, 8),
	"INFO": (9, 12),
	"WARN": (13, 16),
	"WARNING": (13, 16),
	"ERROR": (17, 20),
	"FATAL": (21, 24),
}


class TelemetryModel(BaseModel):
	model_config = ConfigDict(
		extra="forbid",
		allow_inf_nan=False,
		strict=True,
	)

	@model_validator(mode="before")
	@classmethod
	def reject_postgres_incompatible_strings(cls, value: object) -> object:
		def inspect(item: object) -> None:
			if isinstance(item, str):
				if "\x00" in item:
					raise ValueError("strings cannot contain NUL characters")
				try:
					item.encode("utf-8", errors="strict")
				except UnicodeEncodeError as error:
					raise ValueError(
						"strings must contain valid Unicode scalar values"
					) from error
			elif isinstance(item, dict):
				for key, child in item.items():
					inspect(key)
					inspect(child)
			elif isinstance(item, (list, tuple)):
				for child in item:
					inspect(child)

		inspect(value)
		return value


def _validate_timestamp_input(value: object) -> object:
	if isinstance(value, datetime):
		return value
	if not isinstance(value, str) or not _RFC3339_TIMESTAMP.fullmatch(value):
		raise ValueError(
			"timestamp must be an RFC 3339 string with an explicit timezone"
		)
	if value[-1] != "Z":
		offset_hours = int(value[-5:-3])
		offset_minutes = int(value[-2:])
		if offset_hours > 23 or offset_minutes > 59:
			raise ValueError("timestamp timezone offset components are invalid")
	try:
		return datetime.fromisoformat(value.replace("Z", "+00:00"))
	except ValueError as error:
		raise ValueError("timestamp must be a valid RFC 3339 datetime") from error


def _normalize_aware_timestamp(value: datetime) -> datetime:
	if value.utcoffset() is None:
		raise ValueError("timestamp must include a timezone")
	return value.astimezone(timezone.utc)


def _require_non_whitespace(value: str, field_name: str) -> str:
	if not value.strip():
		raise ValueError(f"{field_name} cannot be blank")
	return value


def _contains_sensitive_text(value: str) -> bool:
	return any(pattern.search(value) for pattern in _SENSITIVE_VALUE_PATTERNS)


class InstrumentationScope(TelemetryModel):
	name: Annotated[str, StringConstraints(min_length=1, max_length=128)]
	version: Annotated[str, StringConstraints(max_length=64)] | None = None
	attributes: Attributes = Field(default_factory=dict)

	@field_validator("name")
	@classmethod
	def validate_name(cls, value: str) -> str:
		return _require_non_whitespace(value, "scope.name")

	@field_validator("attributes")
	@classmethod
	def reject_identity_attributes(
		cls,
		value: Attributes,
	) -> Attributes:
		return _validate_non_resource_identity_attributes(value)


class TelemetryEventBase(TelemetryModel):
	idempotency_key: IdempotencyKey
	event_time: datetime
	resource_attributes: Attributes = Field(default_factory=dict)
	scope: InstrumentationScope | None = None

	@field_validator("event_time", mode="before")
	@classmethod
	def require_rfc3339_input(cls, value: object) -> object:
		return _validate_timestamp_input(value)

	@field_validator("event_time")
	@classmethod
	def normalize_event_time(cls, value: datetime) -> datetime:
		return _normalize_aware_timestamp(value)


class GaugePoint(TelemetryModel):
	point_type: Literal["gauge"] = "gauge"
	value: FiniteFloat
	attributes: Attributes = Field(default_factory=dict)

	@field_validator("attributes")
	@classmethod
	def reject_identity_attributes(
		cls,
		value: Attributes,
	) -> Attributes:
		return _validate_non_resource_identity_attributes(value)


class SumPoint(TelemetryModel):
	point_type: Literal["sum"] = "sum"
	value: SumValue
	temporality: Literal["delta", "cumulative"]
	monotonic: StrictBool
	start_time: datetime | None = None
	attributes: Attributes = Field(default_factory=dict)

	@field_validator("start_time", mode="before")
	@classmethod
	def require_rfc3339_start_time(cls, value: object) -> object:
		if value is None:
			return None
		return _validate_timestamp_input(value)

	@field_validator("start_time")
	@classmethod
	def normalize_start_time(cls, value: datetime | None) -> datetime | None:
		if value is None:
			return None
		return _normalize_aware_timestamp(value)

	@field_validator("attributes")
	@classmethod
	def reject_identity_attributes(
		cls,
		value: Attributes,
	) -> Attributes:
		return _validate_non_resource_identity_attributes(value)

	@model_validator(mode="after")
	def validate_temporality(self) -> "SumPoint":
		if self.temporality == "cumulative" and self.start_time is None:
			raise ValueError("cumulative sums require start_time")
		if self.monotonic and self.value < 0:
			raise ValueError("monotonic sums cannot be negative")
		return self


class HistogramPoint(TelemetryModel):
	point_type: Literal["histogram"] = "histogram"
	temporality: Literal["delta", "cumulative"]
	start_time: datetime | None = None
	boundaries: Annotated[list[FiniteFloat], Field(min_length=1, max_length=100)]
	bucket_counts: Annotated[
		list[NonNegativeInt64],
		Field(min_length=2, max_length=101),
	]
	count: NonNegativeInt64
	sum: FiniteFloat | None = None
	min: FiniteFloat | None = None
	max: FiniteFloat | None = None
	attributes: Attributes = Field(default_factory=dict)

	@field_validator("start_time", mode="before")
	@classmethod
	def require_rfc3339_start_time(cls, value: object) -> object:
		if value is None:
			return None
		return _validate_timestamp_input(value)

	@field_validator("start_time")
	@classmethod
	def normalize_start_time(cls, value: datetime | None) -> datetime | None:
		if value is None:
			return None
		return _normalize_aware_timestamp(value)

	@field_validator("attributes")
	@classmethod
	def reject_identity_attributes(
		cls,
		value: Attributes,
	) -> Attributes:
		return _validate_non_resource_identity_attributes(value)

	@model_validator(mode="after")
	def validate_histogram(self) -> "HistogramPoint":
		if self.temporality == "cumulative" and self.start_time is None:
			raise ValueError("cumulative histograms require start_time")
		if len(self.bucket_counts) != len(self.boundaries) + 1:
			raise ValueError(
				"bucket_counts must contain one more item than boundaries"
			)
		if any(
			lower >= upper
			for lower, upper in zip(self.boundaries, self.boundaries[1:])
		):
			raise ValueError("boundaries must be strictly increasing")
		if sum(self.bucket_counts) != self.count:
			raise ValueError("bucket_counts must sum to count")
		if (self.min is None) != (self.max is None):
			raise ValueError("min and max must either both be set or both be null")
		if self.min is not None and self.max is not None:
			if self.min > self.max:
				raise ValueError("min cannot exceed max")
			if self.count == 0:
				raise ValueError("empty histograms cannot have min or max")
			min_bucket = bisect_left(self.boundaries, self.min)
			max_bucket = bisect_left(self.boundaries, self.max)
			if (
				self.bucket_counts[min_bucket] == 0
				or self.bucket_counts[max_bucket] == 0
			):
				raise ValueError(
					"min and max must fall in occupied buckets"
				)
			for index, bucket_count in enumerate(self.bucket_counts):
				if bucket_count == 0:
					continue
				lower_exclusive = (
					self.boundaries[index - 1] if index > 0 else None
				)
				upper_inclusive = (
					self.boundaries[index]
					if index < len(self.boundaries)
					else None
				)
				if (
					lower_exclusive is not None
					and self.max <= lower_exclusive
				) or (
					upper_inclusive is not None
					and self.min > upper_inclusive
				):
					raise ValueError(
						"min and max must be consistent with occupied buckets"
					)
		if self.count == 0 and self.sum not in (None, 0):
			raise ValueError("an empty histogram sum must be null or zero")
		if (
			self.count > 0
			and self.sum is not None
			and self.min is not None
			and self.max is not None
		):
			lower_sum = self.min * self.count
			upper_sum = self.max * self.count
			tolerance = max(
				1e-12,
				abs(lower_sum) * 1e-12,
				abs(upper_sum) * 1e-12,
			)
			if (
				self.sum < lower_sum - tolerance
				or self.sum > upper_sum + tolerance
			):
				raise ValueError("sum must be consistent with min and max")
		return self


MetricPoint: TypeAlias = Annotated[
	GaugePoint | SumPoint | HistogramPoint,
	Field(discriminator="point_type"),
]


class MetricEvent(TelemetryEventBase):
	kind: Literal["metric"]
	metric_name: MetricName
	unit: MetricUnit
	point: MetricPoint

	@field_validator("metric_name", "unit")
	@classmethod
	def validate_metric_text(cls, value: str, info: ValidationInfo) -> str:
		return _require_non_whitespace(value, info.field_name or "metric field")

	@model_validator(mode="after")
	def validate_point_context(self) -> "MetricEvent":
		if (
			self.metric_name == "http.server.request.duration"
			and self.unit != "s"
		):
			raise ValueError(
				"http.server.request.duration must use seconds (unit 's')"
			)
		if (
			self.metric_name == "http.server.request.duration"
			and isinstance(self.point, HistogramPoint)
		):
			nonnegative_values = [
				* self.point.boundaries,
				self.point.sum,
				self.point.min,
				self.point.max,
			]
			if any(
				value is not None and value < 0
				for value in nonnegative_values
			):
				raise ValueError(
					"http.server.request.duration histogram values cannot be negative"
				)
		start_time = getattr(self.point, "start_time", None)
		if start_time is not None and start_time > self.event_time:
			raise ValueError("point start_time cannot be after event_time")
		return self

	@property
	def has_known_measurement_interval(self) -> bool:
		if isinstance(self.point, (SumPoint, HistogramPoint)):
			return self.point.start_time is not None
		return False


class LogEvent(TelemetryEventBase):
	kind: Literal["log"]
	body: Annotated[str, Field(max_length=MAX_LOG_BODY_CHARACTERS)]
	severity_number: Annotated[StrictInt, Field(ge=0, le=24)] = 0
	severity_text: Annotated[str, StringConstraints(max_length=64)] | None = None
	attributes: Attributes = Field(default_factory=dict)

	@field_validator("body")
	@classmethod
	def reject_blank_body(cls, value: str) -> str:
		if not value.strip():
			raise ValueError("log body cannot be blank")
		return value

	@field_validator("attributes")
	@classmethod
	def reject_identity_attributes(
		cls,
		value: Attributes,
	) -> Attributes:
		return _validate_non_resource_identity_attributes(value)

	@field_validator("severity_text")
	@classmethod
	def validate_severity_text(cls, value: str | None) -> str | None:
		if value is not None:
			_require_non_whitespace(value, "severity_text")
		return value

	@model_validator(mode="after")
	def validate_severity_consistency(self) -> "LogEvent":
		if self.severity_number == 0 or self.severity_text is None:
			return self
		severity_range = SEVERITY_TEXT_RANGES.get(
			self.severity_text.upper()
		)
		if (
			severity_range is not None
			and not severity_range[0]
			<= self.severity_number
			<= severity_range[1]
		):
			raise ValueError(
				"severity_number does not match severity_text"
			)
		return self


class ConfigurationChangeEvent(TelemetryEventBase):
	kind: Literal["configuration_change"]
	change_type: Literal["deployment", "configuration"]
	target: NonBlankText
	action: Literal[
		"create",
		"update",
		"delete",
		"deploy",
		"rollback",
		"enable",
		"disable",
	]
	version: SafeVersion | None = None
	fingerprint: SafeVersion | None = None
	metadata: Attributes = Field(default_factory=dict)

	@field_validator("target", "version", "fingerprint")
	@classmethod
	def validate_safe_text(
		cls,
		value: str | None,
		info: ValidationInfo,
	) -> str | None:
		if value is None:
			return None
		field_name = info.field_name or "value"
		_require_non_whitespace(value, field_name)
		if _contains_sensitive_text(value):
			raise ValueError(f"{field_name} contains disallowed sensitive text")
		if "\n" in value or "\r" in value:
			raise ValueError(f"{field_name} must be a single line")
		return value

	@field_validator("metadata")
	@classmethod
	def validate_safe_metadata(cls, value: Attributes) -> Attributes:
		unsupported = set(value) - CONFIGURATION_METADATA_ALLOWLIST
		if unsupported:
			raise ValueError(
				"metadata contains keys outside the configuration-change allowlist"
			)
		for metadata_value in value.values():
			if isinstance(metadata_value, str) and (
				_contains_sensitive_text(metadata_value)
				or "\n" in metadata_value
				or "\r" in metadata_value
			):
				raise ValueError(
					"metadata contains disallowed sensitive or multiline text"
				)
		return value

	@model_validator(mode="after")
	def require_version_or_fingerprint(self) -> "ConfigurationChangeEvent":
		if self.version is None and self.fingerprint is None:
			raise ValueError("version or fingerprint is required")
		attribute_maps = [self.resource_attributes, self.metadata]
		if self.scope is not None:
			attribute_maps.append(self.scope.attributes)
		for attributes in attribute_maps:
			for key, value in attributes.items():
				if _SENSITIVE_ATTRIBUTE_NAME.search(key):
					raise ValueError(
						"configuration-change attributes include a sensitive key"
					)
				if isinstance(value, str) and (
					_contains_sensitive_text(value)
					or "\n" in value
					or "\r" in value
				):
					raise ValueError(
						"configuration-change attributes contain disallowed text"
					)
		return self


TelemetryEventInput: TypeAlias = Annotated[
	MetricEvent | LogEvent | ConfigurationChangeEvent,
	Field(discriminator="kind"),
]


class TelemetryBatch(TelemetryModel):
	contract_version: Literal["1.0"] = CONTRACT_VERSION
	events: Annotated[
		list[TelemetryEventInput],
		Field(min_length=1, max_length=MAX_EVENTS_PER_BATCH),
	]

	@model_validator(mode="after")
	def reject_duplicate_idempotency_keys(self) -> "TelemetryBatch":
		keys = [event.idempotency_key for event in self.events]
		if len(keys) != len(set(keys)):
			raise ValueError(
				"idempotency_key values must be unique within a batch"
			)
		return self


class TelemetryPrincipal(TelemetryModel):
	service_id: UUID
	tenant_id: UUID
	credential_id: UUID
	service_name: Annotated[str, StringConstraints(min_length=1, max_length=150)]
	environment: Annotated[str, StringConstraints(min_length=1, max_length=50)]

	@field_validator("service_name", "environment")
	@classmethod
	def validate_identity_text(cls, value: str, info: ValidationInfo) -> str:
		return _require_non_whitespace(value, info.field_name or "identity")


class NormalizedTelemetryEvent(TelemetryModel):
	"""Validated event ready for persistence; event_id is assigned later."""

	model_config = ConfigDict(
		extra="forbid",
		allow_inf_nan=False,
		strict=True,
		frozen=True,
	)

	contract_version: Literal["1.0"] = CONTRACT_VERSION
	service_id: UUID
	tenant_id: UUID
	credential_id: UUID
	environment: str
	event_time: datetime
	received_at: datetime
	kind: Literal["metric", "log", "configuration_change"]
	payload: dict[str, JsonValue]
	payload_digest: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
	canonicalization_version: Literal["2"] = "2"

	@field_validator("event_time", "received_at")
	@classmethod
	def normalize_timestamps(cls, value: datetime) -> datetime:
		return _normalize_aware_timestamp(value)

	@model_validator(mode="after")
	def freeze_payload(self) -> "NormalizedTelemetryEvent":
		def freeze(value: Any) -> Any:
			if isinstance(value, dict):
				return _FrozenDict(
					{key: freeze(child) for key, child in value.items()}
				)
			if isinstance(value, list):
				return _FrozenList(freeze(child) for child in value)
			return value

		object.__setattr__(self, "payload", freeze(self.payload))
		return self


class _FrozenDict(dict[str, Any]):
	def _reject_mutation(self, *args: Any, **kwargs: Any) -> None:
		raise TypeError("normalized telemetry payloads are immutable")

	__setitem__ = _reject_mutation
	__delitem__ = _reject_mutation
	clear = _reject_mutation
	pop = _reject_mutation
	popitem = _reject_mutation
	setdefault = _reject_mutation
	update = _reject_mutation
	__ior__ = _reject_mutation


class _FrozenList(list[Any]):
	def _reject_mutation(self, *args: Any, **kwargs: Any) -> None:
		raise TypeError("normalized telemetry payloads are immutable")

	__setitem__ = _reject_mutation
	__delitem__ = _reject_mutation
	append = _reject_mutation
	clear = _reject_mutation
	extend = _reject_mutation
	insert = _reject_mutation
	pop = _reject_mutation
	remove = _reject_mutation
	reverse = _reject_mutation
	sort = _reject_mutation
	__iadd__ = _reject_mutation
	__imul__ = _reject_mutation

class TelemetryIngestEventResult(TelemetryModel):
	idempotency_key: IdempotencyKey
	event_id: UUID
	disposition: Literal["accepted", "duplicate"]


class TelemetryIngestResponse(TelemetryModel):
	contract_version: Literal["1.0"] = CONTRACT_VERSION
	submitted_count: Annotated[StrictInt, Field(ge=0, le=MAX_EVENTS_PER_BATCH)]
	accepted_count: Annotated[StrictInt, Field(ge=0, le=MAX_EVENTS_PER_BATCH)]
	duplicate_count: Annotated[StrictInt, Field(ge=0, le=MAX_EVENTS_PER_BATCH)]
	results: list[TelemetryIngestEventResult]

	@model_validator(mode="after")
	def validate_result_counts(self) -> "TelemetryIngestResponse":
		if len(self.results) != self.submitted_count:
			raise ValueError("results count must equal submitted_count")
		if self.accepted_count + self.duplicate_count != self.submitted_count:
			raise ValueError(
				"accepted_count and duplicate_count must total submitted_count"
			)
		if sum(result.disposition == "accepted" for result in self.results) != (
			self.accepted_count
		):
			raise ValueError("accepted_count does not match result dispositions")
		if len({result.idempotency_key for result in self.results}) != len(
			self.results
		):
			raise ValueError("result idempotency keys must be unique")
		return self
