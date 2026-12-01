import json
from uuid import UUID

import pytest
from pydantic import ValidationError
from sqlalchemy import UniqueConstraint

from app.models.service_api_key import ServiceAPIKey
from app.schemas.telemetry import (
	ConfigurationChangeEvent,
	GaugePoint,
	HistogramPoint,
	LogEvent,
	MetricEvent,
	SumPoint,
	TelemetryBatch,
	TelemetryIngestEventResult,
	TelemetryIngestResponse,
)


TIMESTAMP = "2026-01-01T00:00:00Z"


def test_public_key_id_has_one_named_unique_constraint() -> None:
	constraints = [
		constraint
		for constraint in ServiceAPIKey.__table__.constraints
		if isinstance(constraint, UniqueConstraint)
		and tuple(column.name for column in constraint.columns)
		== ("public_key_id",)
	]
	assert len(constraints) == 1
	assert constraints[0].name == "uq_service_api_keys_public_key_id"
	assert ServiceAPIKey.__table__.c.public_key_id.unique is not True


def _metric_event(
	key: str = "metric-1",
	*,
	point: dict[str, object] | None = None,
	**values: object,
) -> dict[str, object]:
	return {
		"kind": "metric",
		"idempotency_key": key,
		"event_time": TIMESTAMP,
		"metric_name": "cpu.utilization",
		"unit": "1",
		"point": point or {"point_type": "gauge", "value": 0.75},
		**values,
	}


def _log_event(
	key: str = "log-1",
	**values: object,
) -> dict[str, object]:
	return {
		"kind": "log",
		"idempotency_key": key,
		"event_time": TIMESTAMP,
		"body": "service started",
		**values,
	}


def _configuration_event(
	key: str = "change-1",
	**values: object,
) -> dict[str, object]:
	return {
		"kind": "configuration_change",
		"idempotency_key": key,
		"event_time": TIMESTAMP,
		"change_type": "deployment",
		"target": "payments-api",
		"action": "deploy",
		"version": "2026.01.01",
		"metadata": {"change_ticket": "OPS-123"},
		**values,
	}


def _parse_batch(events: list[dict[str, object]]) -> TelemetryBatch:
	return TelemetryBatch.model_validate_json(json.dumps({"events": events}))


def test_valid_mixed_batch_uses_discriminated_event_and_point_models() -> None:
	batch = _parse_batch(
		[
			_metric_event(),
			_metric_event(
				"sum-1",
				metric_name="http.server.request.count",
				point={
					"point_type": "sum",
					"value": 4,
					"temporality": "delta",
					"monotonic": True,
				},
			),
			_metric_event(
				"hist-1",
				metric_name="http.server.request.duration",
				unit="s",
				point={
					"point_type": "histogram",
					"temporality": "delta",
					"boundaries": [0.1, 0.5],
					"bucket_counts": [1, 2, 1],
					"count": 4,
					"sum": 1.3,
					"min": 0.1,
					"max": 0.6,
				},
			),
			_log_event(body="  request completed\n"),
			_configuration_event(),
			_configuration_event(
				"config-1",
				change_type="configuration",
				action="update",
				fingerprint="a" * 64,
				version=None,
			),
		]
	)

	assert batch.contract_version == "1.0"
	assert batch.events[0].kind == "metric"
	assert isinstance(batch.events[0], MetricEvent)
	assert isinstance(batch.events[0].point, GaugePoint)
	assert isinstance(batch.events[1].point, SumPoint)
	assert isinstance(batch.events[2].point, HistogramPoint)
	assert isinstance(batch.events[3], LogEvent)
	assert batch.events[3].body == "  request completed\n"
	assert isinstance(batch.events[4], ConfigurationChangeEvent)
	assert batch.events[5].change_type == "configuration"


@pytest.mark.parametrize(
	("event", "message"),
	[
		({"kind": "trace"}, "union_tag_invalid"),
		(_metric_event(point={"point_type": "summary", "value": 1}), "union_tag_invalid"),
	],
)
def test_unknown_discriminators_are_rejected(
	event: dict[str, object],
	message: str,
) -> None:
	with pytest.raises(ValidationError, match=message):
		_parse_batch([event])


@pytest.mark.parametrize(
	"event",
	[
		{**_metric_event(), "unexpected": True},
		{
			**_metric_event(),
			"point": {"point_type": "gauge", "value": 0.5, "extra": 1},
		},
		{**_log_event(), "severity_number": "9"},
		{**_configuration_event(), "tenant_id": "untrusted"},
		{**_configuration_event(), "service_id": "untrusted"},
		{**_configuration_event(), "environment": "untrusted"},
	],
)
def test_unknown_fields_and_type_coercions_are_rejected(
	event: dict[str, object],
) -> None:
	with pytest.raises(ValidationError):
		_parse_batch([event])


@pytest.mark.parametrize(
	"key",
	[
		"",
		"-starts-with-punctuation",
		"contains spaces",
		"non-ascii-é",
		"x" * 129,
	],
)
def test_idempotency_key_grammar_is_ascii_and_bounded(key: str) -> None:
	with pytest.raises(ValidationError):
		_parse_batch([_log_event(key)])


def test_batch_must_be_nonempty_and_at_most_500_events() -> None:
	with pytest.raises(ValidationError):
		_parse_batch([])

	maximum_batch = [_log_event(f"log-{index}") for index in range(500)]
	assert len(_parse_batch(maximum_batch).events) == 500

	events = [_log_event(f"log-{index}") for index in range(501)]
	with pytest.raises(ValidationError, match="at most 500"):
		_parse_batch(events)


def test_attribute_count_and_lengths_are_bounded() -> None:
	with pytest.raises(ValidationError):
		_parse_batch(
			[
				_log_event(
					attributes={f"key-{index}": "v" for index in range(33)}
				)
			]
		)
	with pytest.raises(ValidationError):
		_parse_batch([_log_event(attributes={"x" * 129: "v"})])
	with pytest.raises(ValidationError):
		_parse_batch([_log_event(attributes={"key": "v" * 257})])
	with pytest.raises(ValidationError, match="cannot be blank"):
		_parse_batch([_log_event(attributes={" ": "value"})])


@pytest.mark.parametrize(
	"value",
	[
		["array", "attribute"],
		{"nested": "object"},
	],
)
def test_attributes_reject_non_scalar_values(value: object) -> None:
	with pytest.raises(ValidationError):
		_parse_batch([_log_event(attributes={"invalid": value})])


@pytest.mark.parametrize("key", ["service_id", "tenant_id", "environment"])
def test_attribute_maps_cannot_supply_trusted_database_identity(key: str) -> None:
	with pytest.raises(ValidationError, match="authenticated context"):
		_parse_batch([_log_event(resource_attributes={key: "untrusted"})])


@pytest.mark.parametrize("value", [2**63, -(2**63) - 1])
def test_integer_attributes_use_signed_64_bit_bounds(value: int) -> None:
	with pytest.raises(ValidationError):
		_parse_batch([_log_event(attributes={"counter": value})])


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_attribute_numbers_are_rejected(value: float) -> None:
	with pytest.raises(ValidationError):
		_parse_batch([_log_event(attributes={"sample": value})])


def test_attributes_keep_boolean_distinct_from_integer() -> None:
	event = _parse_batch([_log_event(attributes={"enabled": True})]).events[0]

	assert isinstance(event, LogEvent)
	assert event.attributes["enabled"] is True


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_metric_values_are_rejected(value: float) -> None:
	with pytest.raises(ValidationError):
		GaugePoint.model_validate({"point_type": "gauge", "value": value})


@pytest.mark.parametrize(
	"timestamp",
	[
		"2026-01-01T00:00:00",
		"2026-99-99T00:00:00Z",
		"2026-01-01T00:00:00.1234567Z",
		"2026-01-01T00:00:00+00:60",
		"2026-01-01T00:00:00+24:00",
		"2026-01-01T00:00:00+10:75",
		1767225600,
	],
)
def test_naive_invalid_and_epoch_timestamps_are_rejected(
	timestamp: object,
) -> None:
	with pytest.raises(ValidationError):
		_parse_batch([_log_event(event_time=timestamp)])


def test_json_timestamp_with_offset_is_normalized_to_utc() -> None:
	event = _parse_batch(
		[_log_event(event_time="2026-01-01T05:30:00+05:30")]
	).events[0]

	assert event.event_time.isoformat() == "2026-01-01T00:00:00+00:00"


@pytest.mark.parametrize(
	("point", "message"),
	[
		(
			{
				"point_type": "histogram",
				"temporality": "delta",
				"boundaries": [1.0, 0.5],
				"bucket_counts": [1, 1, 0],
				"count": 2,
			},
			"strictly increasing",
		),
		(
			{
				"point_type": "histogram",
				"temporality": "delta",
				"boundaries": [1.0, 2.0],
				"bucket_counts": [1, 1],
				"count": 2,
			},
			"one more item",
		),
		(
			{
				"point_type": "histogram",
				"temporality": "delta",
				"boundaries": [1.0],
				"bucket_counts": [1, 1],
				"count": 3,
			},
			"sum to count",
		),
		(
			{
				"point_type": "histogram",
				"temporality": "delta",
				"boundaries": [1.0],
				"bucket_counts": [1, 1],
				"count": 2,
				"sum": 9.0,
				"min": 1.0,
				"max": 2.0,
			},
			"consistent with min and max",
		),
		(
			{
				"point_type": "histogram",
				"temporality": "delta",
				"boundaries": [1.0],
				"bucket_counts": [0, 0],
				"count": 0,
				"min": 0.0,
				"max": 0.0,
			},
			"empty histograms",
		),
		(
			{
				"point_type": "histogram",
				"temporality": "delta",
				"boundaries": [0.1, 0.5],
				"bucket_counts": [1, 2, 1],
				"count": 4,
				"sum": 0.9,
				"min": 0.1,
				"max": 0.5,
			},
			"occupied buckets",
		),
		(
			{
				"point_type": "histogram",
				"temporality": "delta",
				"boundaries": [0.1, 0.5],
				"bucket_counts": [0, 1, 1],
				"count": 2,
				"min": 0.1,
				"max": 0.2,
			},
			"occupied buckets",
		),
	],
)
def test_histogram_invariants_are_enforced(
	point: dict[str, object],
	message: str,
) -> None:
	with pytest.raises(ValidationError, match=message):
		_parse_batch([_metric_event(point=point)])


def test_histogram_rejects_negative_bucket_counts() -> None:
	point = {
		"point_type": "histogram",
		"temporality": "delta",
		"boundaries": [1.0],
		"bucket_counts": [-1, 1],
		"count": 0,
	}

	with pytest.raises(ValidationError):
		_parse_batch([_metric_event(point=point)])


def test_histogram_rejects_non_finite_boundaries() -> None:
	point = {
		"point_type": "histogram",
		"temporality": "delta",
		"boundaries": [float("inf")],
		"bucket_counts": [0, 0],
		"count": 0,
	}

	with pytest.raises(ValidationError):
		HistogramPoint.model_validate(point)


def test_histogram_accepts_extrema_consistent_with_exclusive_and_inclusive_buckets() -> None:
	point = {
		"point_type": "histogram",
		"temporality": "delta",
		"boundaries": [0.1, 0.5],
		"bucket_counts": [1, 2, 1],
		"count": 4,
		"sum": 1.3,
		"min": 0.1,
		"max": 0.6,
	}

	assert HistogramPoint.model_validate(point).max == 0.6


def test_cumulative_sum_requires_start_time_and_monotonic_sum_is_nonnegative() -> None:
	cumulative_without_start = {
		"point_type": "sum",
		"value": 1.0,
		"temporality": "cumulative",
		"monotonic": True,
	}
	negative_monotonic = {
		"point_type": "sum",
		"value": -1.0,
		"temporality": "delta",
		"monotonic": True,
	}

	for point, message in (
		(cumulative_without_start, "require start_time"),
		(negative_monotonic, "cannot be negative"),
	):
		with pytest.raises(ValidationError, match=message):
			_parse_batch(
				[_metric_event(point=point, metric_name="request.count")]
			)


def test_non_monotonic_sum_can_be_negative_and_start_must_precede_event() -> None:
	point = {
		"point_type": "sum",
		"value": -1.0,
		"temporality": "delta",
		"monotonic": False,
	}
	assert isinstance(_parse_batch([_metric_event(point=point)]).events[0], MetricEvent)

	point["start_time"] = "2026-01-02T00:00:00Z"
	with pytest.raises(ValidationError, match="after event_time"):
		_parse_batch([_metric_event(point=point)])


def test_cumulative_metric_start_time_is_preserved_and_temporality_is_required() -> None:
	point = {
		"point_type": "sum",
		"value": 2.0,
		"temporality": "cumulative",
		"monotonic": True,
		"start_time": "2025-12-31T23:00:00Z",
	}
	event = _parse_batch([_metric_event(point=point)]).events[0]

	assert isinstance(event, MetricEvent)
	assert isinstance(event.point, SumPoint)
	assert event.point.start_time is not None
	assert event.point.start_time.isoformat() == "2025-12-31T23:00:00+00:00"
	with pytest.raises(ValidationError):
		_parse_batch(
			[_metric_event(point={**point, "temporality": "total"})]
		)


def test_delta_metrics_without_start_time_are_not_interval_eligible_for_slos() -> None:
	without_interval = _parse_batch(
		[
			_metric_event(
				point={
					"point_type": "sum",
					"value": 4,
					"temporality": "delta",
					"monotonic": True,
				}
			)
		]
	).events[0]
	with_interval = _parse_batch(
		[
			_metric_event(
				point={
					"point_type": "sum",
					"value": 4,
					"temporality": "delta",
					"monotonic": True,
					"start_time": "2025-12-31T23:59:00Z",
				}
			)
		]
	).events[0]

	assert isinstance(without_interval, MetricEvent)
	assert isinstance(with_interval, MetricEvent)
	assert without_interval.has_known_measurement_interval is False
	assert with_interval.has_known_measurement_interval is True


@pytest.mark.parametrize("value", [2**53 + 1, 2**63 - 1])
def test_sum_integer_values_preserve_signed_64_bit_precision(value: int) -> None:
	event = _parse_batch(
		[
			_metric_event(
				point={
					"point_type": "sum",
					"value": value,
					"temporality": "delta",
					"monotonic": True,
				}
			)
		]
	).events[0]

	assert isinstance(event, MetricEvent)
	assert isinstance(event.point, SumPoint)
	assert event.point.value == value
	assert isinstance(event.point.value, int)


@pytest.mark.parametrize("value", [2**63, -(2**63) - 1])
def test_sum_integer_values_reject_values_outside_signed_64_bit_bounds(
	value: int,
) -> None:
	with pytest.raises(ValidationError, match="signed 64-bit"):
		_parse_batch(
			[
				_metric_event(
					point={
						"point_type": "sum",
						"value": value,
						"temporality": "delta",
						"monotonic": False,
					}
				)
			]
		)


def test_cumulative_counter_reset_is_preserved_for_later_processing() -> None:
	start_time = "2025-12-31T23:00:00Z"
	first = _metric_event(
		"counter-1",
		metric_name="requests.total",
		point={
			"point_type": "sum",
			"value": 100.0,
			"temporality": "cumulative",
			"monotonic": True,
			"start_time": start_time,
		},
	)
	reset = _metric_event(
		"counter-2",
		metric_name="requests.total",
		point={
			"point_type": "sum",
			"value": 2.0,
			"temporality": "cumulative",
			"monotonic": True,
			"start_time": start_time,
		},
	)
	batch = _parse_batch([first, reset])

	assert isinstance(batch.events[0], MetricEvent)
	assert isinstance(batch.events[1], MetricEvent)
	assert isinstance(batch.events[0].point, SumPoint)
	assert isinstance(batch.events[1].point, SumPoint)
	assert batch.events[0].point.value == 100.0
	assert batch.events[1].point.value == 2.0
	assert batch.events[0].point.start_time == batch.events[1].point.start_time


def test_http_request_duration_requires_seconds() -> None:
	with pytest.raises(ValidationError, match="must use seconds"):
		_parse_batch(
			[
				_metric_event(
					metric_name="http.server.request.duration",
					unit="ms",
				)
			]
		)


def test_http_request_duration_histogram_values_cannot_be_negative() -> None:
	with pytest.raises(ValidationError, match="cannot be negative"):
		_parse_batch(
			[
				_metric_event(
					metric_name="http.server.request.duration",
					unit="s",
					point={
						"point_type": "histogram",
						"temporality": "delta",
						"boundaries": [0.5],
						"bucket_counts": [1, 1],
						"count": 2,
						"sum": 0.5,
						"min": -0.5,
						"max": 1.0,
					},
				)
			]
		)


@pytest.mark.parametrize(
	("event", "message"),
	[
		(
			_metric_event(
				point={
					"point_type": "gauge",
					"value": 1.0,
					"attributes": {"service.name": "untrusted"},
				}
			),
			"resource_attributes",
		),
		(
			_log_event(attributes={"deployment.environment.name": "staging"}),
			"resource_attributes",
		),
		(
			_log_event(
				scope={"name": "logger", "attributes": {"tenant.id": "other"}}
			),
			"resource_attributes",
		),
	],
)
def test_trusted_identity_attributes_are_resource_scoped_only(
	event: dict[str, object],
	message: str,
) -> None:
	with pytest.raises(ValidationError, match=message):
		_parse_batch([event])


def test_metric_name_and_unit_are_required() -> None:
	for event in (
		{key: value for key, value in _metric_event().items() if key != "metric_name"},
		{key: value for key, value in _metric_event().items() if key != "unit"},
	):
		with pytest.raises(ValidationError):
			_parse_batch([event])


def test_log_severity_mapping_and_meaningful_whitespace() -> None:
	event = _parse_batch(
		[
			_log_event(
				body="  warning\n",
				severity_number=13,
				severity_text="WARN",
			)
		]
	).events[0]

	assert isinstance(event, LogEvent)
	assert event.body == "  warning\n"
	assert event.severity_text == "WARN"


@pytest.mark.parametrize(
	("severity_text", "severity_number"),
	[
		("TRACE", 1),
		("DEBUG", 5),
		("INFO", 9),
		("WARN", 13),
		("ERROR", 17),
		("FATAL", 21),
	],
)
def test_log_severity_text_ranges(
	severity_text: str,
	severity_number: int,
) -> None:
	event = _parse_batch(
		[
			_log_event(
				severity_number=severity_number,
				severity_text=severity_text,
			)
		]
	).events[0]

	assert isinstance(event, LogEvent)
	assert event.severity_text == severity_text


def test_log_rejects_blank_body_invalid_severity_and_mismatch() -> None:
	for event in (
		_log_event(body=" \t\n"),
		_log_event(severity_number=25),
		_log_event(severity_number=9, severity_text="ERROR"),
	):
		with pytest.raises(ValidationError):
			_parse_batch([event])


@pytest.mark.parametrize(
	("event", "message", "json_input"),
	[
		(_log_event(body="text\x00with nul"), "NUL", True),
		(_log_event(body="invalid\ud800surrogate"), None, False),
		(
			_log_event(attributes={"invalid\ud800key": "value"}),
			None,
			False,
		),
		(_configuration_event(target="bad\x00target"), "NUL", True),
	],
)
def test_postgres_jsonb_incompatible_text_is_rejected(
	event: dict[str, object],
	message: str | None,
	json_input: bool,
) -> None:
	with pytest.raises(ValidationError) as error:
		if json_input:
			_parse_batch([event])
		else:
			TelemetryBatch.model_validate({"events": [event]})
	if message is not None:
		assert message in str(error.value)


def test_log_body_limit_and_severity_text_range_alias() -> None:
	event = _parse_batch(
		[
			_log_event(
				body="x" * 16_384,
				severity_number=13,
				severity_text="WARNING",
			)
		]
	).events[0]
	assert isinstance(event, LogEvent)
	assert len(event.body) == 16_384
	with pytest.raises(ValidationError):
		_parse_batch([_log_event(body="x" * 16_385)])


def test_configuration_change_requires_safe_allowlisted_metadata() -> None:
	with pytest.raises(ValidationError, match="version or fingerprint"):
		_parse_batch(
			[_configuration_event(version=None, metadata={})]
		)
	with pytest.raises(ValidationError, match="allowlist"):
		_parse_batch(
			[
				_configuration_event(
					metadata={"password": "not-accepted"}
				)
			]
		)
	with pytest.raises(ValidationError, match="sensitive"):
		_parse_batch(
			[
				_configuration_event(
					metadata={"source": "token=abc123"}
				)
			]
		)
	with pytest.raises(ValidationError, match="sensitive key"):
		_parse_batch(
			[
				_configuration_event(
					resource_attributes={"access_token": "redacted"}
				)
			]
		)
	with pytest.raises(ValidationError):
		_parse_batch(
			[
				_configuration_event(
					target="PAYMENT_TOKEN=not-a-safe-target"
				)
			]
		)


def test_batch_rejects_repeated_idempotency_keys() -> None:
	for repeated in (
		_log_event("same-key"),
		_log_event("same-key", body="different payload"),
	):
		with pytest.raises(ValidationError, match="unique within a batch"):
			_parse_batch([_log_event("same-key"), repeated])


def test_response_contract_checks_counts_and_dispositions() -> None:
	response = TelemetryIngestResponse(
		submitted_count=1,
		accepted_count=1,
		duplicate_count=0,
		results=[
			TelemetryIngestEventResult(
				idempotency_key="key-1",
				event_id=UUID("c3f4aaf0-fdb8-4ed8-bd9b-0be2ea9220d2"),
				disposition="accepted",
			)
		],
	)

	assert response.contract_version == "1.0"
	assert response.accepted_count == 1
	with pytest.raises(ValidationError, match="must equal submitted_count"):
		TelemetryIngestResponse(
			submitted_count=2,
			accepted_count=1,
			duplicate_count=0,
			results=response.results,
		)
