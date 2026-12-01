"""Pure normalization and canonical payload hashing for telemetry events."""

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from app.schemas.telemetry import (
	CONTRACT_VERSION,
	MAX_FUTURE_TIMESTAMP_SKEW_SECONDS,
	MAX_NORMALIZED_RESOURCE_ATTRIBUTES,
	NormalizedTelemetryEvent,
	TelemetryEventInput,
	TelemetryPrincipal,
)


CANONICALIZATION_VERSION = "2"
MAX_FUTURE_TIMESTAMP_SKEW = timedelta(
	seconds=MAX_FUTURE_TIMESTAMP_SKEW_SECONDS
)
_IDENTITY_RESOURCE_ATTRIBUTES = (
	"service.name",
	"deployment.environment.name",
	"tenant.id",
)


class TelemetryNormalizationError(ValueError):
	"""Raised when a valid producer event conflicts with trusted context."""


def _validate_jsonb_strings(value: Any) -> None:
	if isinstance(value, str):
		if "\x00" in value:
			raise ValueError("canonical payload strings cannot contain NUL")
		try:
			value.encode("utf-8", errors="strict")
		except UnicodeEncodeError as error:
			raise ValueError(
				"canonical payload strings must be valid Unicode"
			) from error
	elif isinstance(value, dict):
		for key, child in value.items():
			_validate_jsonb_strings(key)
			_validate_jsonb_strings(child)
	elif isinstance(value, (list, tuple)):
		for child in value:
			_validate_jsonb_strings(child)


def canonical_payload_bytes(payload: dict[str, Any]) -> bytes:
	"""Serialize a canonical JSON-compatible payload as UTF-8 bytes."""
	_validate_jsonb_strings(payload)
	return json.dumps(
		payload,
		sort_keys=True,
		separators=(",", ":"),
		ensure_ascii=False,
		allow_nan=False,
	).encode("utf-8")


def compute_payload_digest(payload: dict[str, Any]) -> str:
	"""Hash a payload using the versioned canonicalization contract."""
	canonical = canonical_payload_bytes(payload)
	versioned_payload = (
		CANONICALIZATION_VERSION.encode("ascii") + b"\x00" + canonical
	)
	return hashlib.sha256(versioned_payload).hexdigest()


def _producer_payload(event: TelemetryEventInput) -> dict[str, Any]:
	event_payload = event.model_dump(
		mode="json",
		by_alias=False,
		exclude_unset=False,
		exclude_defaults=False,
		exclude_none=False,
	)
	resource_attributes = dict(event_payload["resource_attributes"])
	for identity_attribute in _IDENTITY_RESOURCE_ATTRIBUTES:
		resource_attributes.pop(identity_attribute, None)
	event_payload["resource_attributes"] = resource_attributes
	return {
		"contract_version": CONTRACT_VERSION,
		"event": event_payload,
	}


def _normalized_payload(
	event: TelemetryEventInput,
	principal: TelemetryPrincipal,
) -> dict[str, Any]:
	payload = event.model_dump(
		mode="json",
		by_alias=False,
		exclude_unset=False,
		exclude_defaults=False,
		exclude_none=False,
	)
	resource_attributes = dict(payload["resource_attributes"])

	trusted_attributes = {
		"service.name": principal.service_name,
		"deployment.environment.name": principal.environment,
		"tenant.id": str(principal.tenant_id),
	}
	for attribute_name, trusted_value in trusted_attributes.items():
		producer_value = resource_attributes.get(attribute_name)
		if producer_value is not None and producer_value != trusted_value:
			raise TelemetryNormalizationError(
				f"resource attribute {attribute_name!r} conflicts with "
				"authenticated service identity"
			)
		resource_attributes[attribute_name] = trusted_value

	if len(resource_attributes) > MAX_NORMALIZED_RESOURCE_ATTRIBUTES:
		raise TelemetryNormalizationError(
			"trusted identity enrichment exceeds the normalized resource "
			f"attribute limit of {MAX_NORMALIZED_RESOURCE_ATTRIBUTES}"
		)

	payload["resource_attributes"] = resource_attributes
	return payload


def payload_for_persistence(
	event: NormalizedTelemetryEvent,
	principal: TelemetryPrincipal,
) -> dict[str, Any]:
	"""Verify trusted identity and payload integrity before making a copy."""
	if (
		event.service_id != principal.service_id
		or event.tenant_id != principal.tenant_id
		or event.credential_id != principal.credential_id
		or event.environment != principal.environment
	):
		raise TelemetryNormalizationError(
			"normalized envelope identity conflicts with authenticated principal"
		)
	if (
		event.contract_version != CONTRACT_VERSION
		or event.canonicalization_version != CANONICALIZATION_VERSION
	):
		raise TelemetryNormalizationError(
			"normalized event contract or canonicalization version is unsupported"
		)
	payload = json.loads(
		json.dumps(
			event.payload,
			ensure_ascii=False,
			allow_nan=False,
			separators=(",", ":"),
		)
	)
	resource_attributes = payload.get("resource_attributes")
	if not isinstance(resource_attributes, dict):
		raise TelemetryNormalizationError(
			"normalized resource attributes are not a JSON object"
		)
	if len(resource_attributes) > MAX_NORMALIZED_RESOURCE_ATTRIBUTES:
		raise TelemetryNormalizationError(
			"normalized resource attributes exceed the allowed limit"
		)
	expected_attributes = {
		"service.name": principal.service_name,
		"deployment.environment.name": principal.environment,
		"tenant.id": str(principal.tenant_id),
	}
	for name, expected in expected_attributes.items():
		if resource_attributes.get(name) != expected:
			raise TelemetryNormalizationError(
				f"normalized resource identity {name!r} conflicts with principal"
			)
	if (
		payload.get("kind") != event.kind
		or payload.get("idempotency_key") is None
		or not isinstance(payload.get("event_time"), str)
	):
		raise TelemetryNormalizationError(
			"normalized payload fields conflict with the event envelope"
		)
	try:
		payload_event_time = datetime.fromisoformat(
			payload["event_time"].replace("Z", "+00:00")
		)
	except ValueError as error:
		raise TelemetryNormalizationError(
			"normalized payload event_time is invalid"
		) from error
	if (
		payload_event_time.utcoffset() is None
		or payload_event_time.astimezone(timezone.utc) != event.event_time
	):
		raise TelemetryNormalizationError(
			"normalized payload event_time conflicts with the event envelope"
		)
	digest_payload = json.loads(
		json.dumps(
			payload,
			ensure_ascii=False,
			allow_nan=False,
			separators=(",", ":"),
		)
	)
	digest_attributes = digest_payload["resource_attributes"]
	for identity_attribute in _IDENTITY_RESOURCE_ATTRIBUTES:
		digest_attributes.pop(identity_attribute, None)
	producer_payload = {
		"contract_version": event.contract_version,
		"event": digest_payload,
	}
	if compute_payload_digest(producer_payload) != event.payload_digest:
		raise TelemetryNormalizationError(
			"normalized payload no longer matches its producer digest"
		)
	return payload


def normalize_event(
	principal: TelemetryPrincipal,
	event: TelemetryEventInput,
	received_at: datetime,
) -> NormalizedTelemetryEvent:
	"""Normalize one validated event without assigning its persistent event ID."""
	if received_at.utcoffset() is None:
		raise TelemetryNormalizationError("received_at must include a timezone")
	normalized_received_at = received_at.astimezone(timezone.utc)
	if event.event_time > normalized_received_at + MAX_FUTURE_TIMESTAMP_SKEW:
		raise TelemetryNormalizationError(
			"event_time exceeds the permitted future timestamp skew"
		)

	producer_payload = _producer_payload(event)
	digest = compute_payload_digest(producer_payload)
	normalized_payload = _normalized_payload(event, principal)

	return NormalizedTelemetryEvent(
		contract_version=CONTRACT_VERSION,
		service_id=principal.service_id,
		tenant_id=principal.tenant_id,
		credential_id=principal.credential_id,
		environment=principal.environment,
		event_time=event.event_time,
		received_at=normalized_received_at,
		kind=event.kind,
		payload=normalized_payload,
		payload_digest=digest,
		canonicalization_version=CANONICALIZATION_VERSION,
	)
