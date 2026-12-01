import hashlib
import json
import math
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.schemas.telemetry import (
	NormalizedTelemetryEvent,
	TelemetryBatch,
	TelemetryPrincipal,
)
from app.services.telemetry_normalization import (
	CANONICALIZATION_VERSION,
	TelemetryNormalizationError,
	canonical_payload_bytes,
	compute_payload_digest,
	normalize_event,
	payload_for_persistence,
)


RECEIVED_AT = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)


def _principal() -> TelemetryPrincipal:
	return TelemetryPrincipal(
		service_id=uuid4(),
		tenant_id=uuid4(),
		credential_id=uuid4(),
		service_name="payments-api",
		environment="production",
	)


def _metric_payload(
	*,
	event_time: str = "2026-01-01T00:00:00Z",
	value: int | float = 0.75,
	resource_attributes: dict[str, object] | None = None,
	point_attributes: dict[str, object] | None = None,
) -> dict[str, object]:
	return {
		"kind": "metric",
		"idempotency_key": "producer-key-1",
		"event_time": event_time,
		"resource_attributes": resource_attributes or {},
		"metric_name": "cpu.utilization",
		"unit": "1",
		"point": {
			"point_type": "gauge",
			"value": value,
			"attributes": point_attributes or {},
		},
	}


def _parse_event(payload: dict[str, object]):
	return TelemetryBatch.model_validate_json(
		json.dumps({"events": [payload]})
	).events[0]


def _sum_payload(value: int | float) -> dict[str, object]:
	return {
		**_metric_payload(),
		"metric_name": "requests.total",
		"point": {
			"point_type": "sum",
			"value": value,
			"temporality": "delta",
			"monotonic": True,
		},
	}


def test_canonical_json_is_sorted_compact_utf8_and_versioned() -> None:
	payload = {"z": "é", "a": {"b": 2, "a": 1}}
	canonical = canonical_payload_bytes(payload)

	assert canonical == '{"a":{"a":1,"b":2},"z":"é"}'.encode("utf-8")
	assert compute_payload_digest(payload) == hashlib.sha256(
		CANONICALIZATION_VERSION.encode("ascii")
		+ b"\x00"
		+ canonical
	).hexdigest()


def test_canonical_json_rejects_non_finite_values() -> None:
	with pytest.raises(ValueError):
		compute_payload_digest({"value": math.nan})
	with pytest.raises(ValueError):
		compute_payload_digest({"value": math.inf})

@pytest.mark.parametrize("value", ["text\x00with nul", "invalid\ud800surrogate"])
def test_canonical_json_rejects_postgres_incompatible_strings(value: str) -> None:
	with pytest.raises(ValueError):
		compute_payload_digest({"value": value})


def test_normalization_injects_trusted_identity_without_assigning_event_id() -> None:
	principal = _principal()
	normalized = normalize_event(
		principal,
		_parse_event(_metric_payload()),
		RECEIVED_AT,
	)

	assert normalized.service_id == principal.service_id
	assert normalized.tenant_id == principal.tenant_id
	assert normalized.credential_id == principal.credential_id
	assert normalized.contract_version == "1.0"
	assert normalized.environment == "production"
	assert normalized.payload["resource_attributes"] == {
		"service.name": "payments-api",
		"deployment.environment.name": "production",
		"tenant.id": str(principal.tenant_id),
	}
	assert normalized.received_at == RECEIVED_AT
	assert not hasattr(normalized, "event_id")


@pytest.mark.parametrize(
	("resource_attributes", "message"),
	[
		({"service.name": "other-service"}, "service.name"),
		({"deployment.environment.name": "staging"}, "deployment.environment.name"),
		({"tenant.id": str(uuid4())}, "tenant.id"),
	],
)
def test_normalization_rejects_conflicting_or_untrusted_identity(
	resource_attributes: dict[str, object],
	message: str,
) -> None:
	with pytest.raises(TelemetryNormalizationError, match=message):
		normalize_event(
			_principal(),
			_parse_event(_metric_payload(resource_attributes=resource_attributes)),
			RECEIVED_AT,
		)


def test_matching_producer_identity_is_accepted_and_not_digest_material() -> None:
	principal = _principal()
	without_identity = normalize_event(
		principal,
		_parse_event(_metric_payload()),
		RECEIVED_AT,
	)
	with_identity = normalize_event(
		principal,
		_parse_event(
			_metric_payload(
				resource_attributes={
					"service.name": principal.service_name,
					"deployment.environment.name": principal.environment,
					"tenant.id": str(principal.tenant_id),
				}
			)
		),
		RECEIVED_AT,
	)

	assert without_identity.payload_digest == with_identity.payload_digest
	assert with_identity.payload == without_identity.payload


def test_equivalent_utc_instants_and_attribute_order_have_same_digest() -> None:
	first = _parse_event(
		_metric_payload(
			event_time="2026-01-01T00:00:00Z",
			point_attributes={"a": 1, "b": "two"},
		)
	)
	second = _parse_event(
		_metric_payload(
			event_time="2026-01-01T01:00:00+01:00",
			point_attributes={"b": "two", "a": 1},
		)
	)
	principal = _principal()

	first_normalized = normalize_event(principal, first, RECEIVED_AT)
	second_normalized = normalize_event(principal, second, RECEIVED_AT)

	assert first_normalized.event_time == second_normalized.event_time
	assert first_normalized.payload_digest == second_normalized.payload_digest


def test_meaningful_payload_change_changes_digest() -> None:
	principal = _principal()
	first = normalize_event(
		principal,
		_parse_event(_metric_payload(value=0.75)),
		RECEIVED_AT,
	)
	second = normalize_event(
		principal,
		_parse_event(_metric_payload(value=0.8)),
		RECEIVED_AT,
	)

	assert first.payload_digest != second.payload_digest


def test_gauge_integer_and_float_inputs_have_the_same_digest() -> None:
	principal = _principal()
	integer_input = normalize_event(
		principal,
		_parse_event(_metric_payload(value=1)),
		RECEIVED_AT,
	)
	float_input = normalize_event(
		principal,
		_parse_event(_metric_payload(value=1.0)),
		RECEIVED_AT,
	)

	assert integer_input.payload_digest == float_input.payload_digest
	point = integer_input.payload["point"]
	assert isinstance(point, dict)
	assert point["value"] == 1.0
	assert isinstance(point["value"], float)


def test_sum_integer_and_float_inputs_have_distinct_canonical_forms() -> None:
	principal = _principal()
	integer_input = normalize_event(
		principal,
		_parse_event(_sum_payload(1)),
		RECEIVED_AT,
	)
	float_input = normalize_event(
		principal,
		_parse_event(_sum_payload(1.0)),
		RECEIVED_AT,
	)

	assert integer_input.payload_digest != float_input.payload_digest
	point = integer_input.payload["point"]
	assert isinstance(point, dict)
	assert point["value"] == 1
	assert isinstance(point["value"], int)


def test_distinct_large_sum_integers_produce_distinct_digests() -> None:
	principal = _principal()
	first = normalize_event(
		principal,
		_parse_event(_sum_payload(2**53)),
		RECEIVED_AT,
	)
	second = normalize_event(
		principal,
		_parse_event(_sum_payload(2**53 + 1)),
		RECEIVED_AT,
	)

	assert first.payload_digest != second.payload_digest
	assert first.payload["point"]["value"] == 2**53
	assert second.payload["point"]["value"] == 2**53 + 1


def test_receipt_time_does_not_change_digest_or_payload() -> None:
	event = _parse_event(_metric_payload())
	principal = _principal()
	first = normalize_event(principal, event, RECEIVED_AT)
	second = normalize_event(
		principal,
		event,
		RECEIVED_AT + timedelta(minutes=5),
	)

	assert first.payload_digest == second.payload_digest
	assert first.payload == second.payload
	assert first.received_at != second.received_at


def test_canonical_defaults_and_nulls_are_included_consistently() -> None:
	principal = _principal()
	omitted = normalize_event(
		principal,
		_parse_event(_metric_payload()),
		RECEIVED_AT,
	)
	explicit = normalize_event(
		principal,
		_parse_event(
			{
				**_metric_payload(),
				"scope": None,
				"resource_attributes": {},
				"point": {
					"point_type": "gauge",
					"value": 0.75,
					"attributes": {},
				},
			}
		),
		RECEIVED_AT,
	)

	assert omitted.payload_digest == explicit.payload_digest
	assert omitted.payload["scope"] is None


def test_integer_and_float_attribute_values_have_distinct_canonical_forms() -> None:
	principal = _principal()
	integer_attribute = normalize_event(
		principal,
		_parse_event(_metric_payload(point_attributes={"sample": 1})),
		RECEIVED_AT,
	)
	float_attribute = normalize_event(
		principal,
		_parse_event(_metric_payload(point_attributes={"sample": 1.0})),
		RECEIVED_AT,
	)

	assert integer_attribute.payload_digest != float_attribute.payload_digest


def test_future_timestamp_skew_boundary_is_inclusive() -> None:
	principal = _principal()
	at_boundary = _parse_event(
		_metric_payload(event_time="2026-01-01T00:01:00Z")
	)
	normalized = normalize_event(principal, at_boundary, RECEIVED_AT)

	assert normalized.event_time == RECEIVED_AT + timedelta(seconds=60)

	beyond_boundary = _parse_event(
		_metric_payload(event_time="2026-01-01T00:01:00.000001Z")
	)
	with pytest.raises(TelemetryNormalizationError, match="future timestamp skew"):
		normalize_event(principal, beyond_boundary, RECEIVED_AT)


def test_received_at_must_be_timezone_aware() -> None:
	with pytest.raises(TelemetryNormalizationError, match="received_at"):
		normalize_event(
			_principal(),
			_parse_event(_metric_payload()),
			RECEIVED_AT.replace(tzinfo=None),
		)


def test_normalized_event_contract_keeps_persistence_identity_separate() -> None:
	event = normalize_event(
		_principal(),
		_parse_event(_metric_payload()),
		RECEIVED_AT,
	)

	assert isinstance(event, NormalizedTelemetryEvent)
	assert "service_id" not in event.payload
	assert "tenant_id" not in event.payload
	assert "credential_id" not in event.payload
	assert "received_at" not in event.payload


def test_normalized_payload_is_deeply_immutable_and_storage_copy_is_detached() -> None:
	principal = _principal()
	event = normalize_event(
		principal,
		_parse_event(_metric_payload()),
		RECEIVED_AT,
	)

	with pytest.raises(TypeError, match="immutable"):
		event.payload["point"]["value"] = 0.9

	persisted_payload = payload_for_persistence(event, principal)
	persisted_payload["point"]["value"] = 0.9
	assert event.payload["point"]["value"] == 0.75
	assert payload_for_persistence(event, principal)["point"]["value"] == 0.75


def test_persistence_boundary_rejects_payload_changed_after_normalization() -> None:
	principal = _principal()
	event = normalize_event(
		principal,
		_parse_event(_metric_payload()),
		RECEIVED_AT,
	)
	changed_payload = payload_for_persistence(event, principal)
	changed_payload["point"]["value"] = 0.9
	object.__setattr__(event, "payload", changed_payload)

	with pytest.raises(TelemetryNormalizationError, match="producer digest"):
		payload_for_persistence(event, principal)


def test_persistence_boundary_checks_trusted_identity_outside_producer_digest() -> None:
	principal = _principal()
	event = normalize_event(
		principal,
		_parse_event(_metric_payload()),
		RECEIVED_AT,
	)
	tampered = payload_for_persistence(event, principal)
	tampered["resource_attributes"]["service.name"] = "wrong-service"
	object.__setattr__(event, "payload", tampered)

	with pytest.raises(TelemetryNormalizationError, match="service.name"):
		payload_for_persistence(event, principal)


def test_persistence_boundary_checks_principal_and_payload_envelope() -> None:
	principal = _principal()
	event = normalize_event(
		principal,
		_parse_event(_metric_payload()),
		RECEIVED_AT,
	)
	with pytest.raises(TelemetryNormalizationError, match="envelope identity"):
		payload_for_persistence(event, _principal())

	tampered = payload_for_persistence(event, principal)
	tampered["kind"] = "log"
	object.__setattr__(event, "payload", tampered)
	with pytest.raises(TelemetryNormalizationError, match="event envelope"):
		payload_for_persistence(event, principal)


def test_trusted_identity_enrichment_enforces_normalized_resource_limit() -> None:
	principal = _principal()
	within_limit = _parse_event(
		_metric_payload(
			resource_attributes={
				f"producer-{index}": "value" for index in range(29)
			}
		)
	)
	normalized = normalize_event(principal, within_limit, RECEIVED_AT)
	assert len(normalized.payload["resource_attributes"]) == 32

	over_limit = _parse_event(
		_metric_payload(
			resource_attributes={
				f"producer-{index}": "value" for index in range(30)
			}
		)
	)
	with pytest.raises(TelemetryNormalizationError, match="attribute limit"):
		normalize_event(principal, over_limit, RECEIVED_AT)
