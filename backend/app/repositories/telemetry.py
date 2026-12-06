"""Atomic telemetry persistence primitives; caller owns the transaction."""

from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models.telemetry import OutboxEvent, TelemetryEvent, TelemetryEventKey
from app.schemas.telemetry import (
	NormalizedTelemetryEvent,
	TelemetryIngestEventResult,
	TelemetryPrincipal,
)
from app.services.telemetry_normalization import payload_for_persistence

DESTINATION = "calmops:telemetry"
# One signed 64-bit PostgreSQL advisory lock ID reserved for CALMOPS1.
TELEMETRY_INGESTION_ADMISSION_LOCK_ID = 0x43414C4D4F505331


class IdempotencyConflict(Exception):
	pass


def acquire_ingestion_admission_lock(db: Session) -> None:
	"""Hold the global admission lock through the surrounding transaction."""
	db.execute(
		select(
			func.pg_advisory_xact_lock(
				TELEMETRY_INGESTION_ADMISSION_LOCK_ID
			)
		)
	)


def persist(
	db: Session,
	event: NormalizedTelemetryEvent,
	principal: TelemetryPrincipal,
	key: str,
) -> TelemetryIngestEventResult:
	"""Persist after acquiring the admission lock and validating capacity."""
	payload = payload_for_persistence(event, principal)
	if payload["idempotency_key"] != key:
		raise ValueError("Idempotency identity mismatch")

	event_id = uuid4()
	scope = {
		"service_id": event.service_id,
		"tenant_id": event.tenant_id,
		"credential_id": event.credential_id,
		"event_time": event.event_time,
		"received_at": event.received_at,
	}
	inserted_event_id = db.scalar(
		insert(TelemetryEventKey)
		.values(
			event_id=event_id,
			**scope,
			idempotency_key=key,
			payload_digest=event.payload_digest,
			canonicalization_version=event.canonicalization_version,
		)
		.on_conflict_do_nothing(
			constraint="uq_telemetry_service_key",
		)
		.returning(TelemetryEventKey.event_id)
	)
	if inserted_event_id is None:
		existing = db.execute(
			select(TelemetryEventKey).where(
				TelemetryEventKey.service_id == event.service_id,
				TelemetryEventKey.idempotency_key == key,
			)
		).scalar_one()
		if (
			existing.payload_digest != event.payload_digest
			or existing.canonicalization_version
			!= event.canonicalization_version
			or existing.tenant_id != event.tenant_id
			or existing.service_id != event.service_id
			or existing.event_time != event.event_time
		):
			raise IdempotencyConflict()
		return TelemetryIngestEventResult(
			idempotency_key=key,
			event_id=existing.event_id,
			disposition="duplicate",
		)

	db.add(
		TelemetryEvent(
			event_id=event_id,
			**scope,
			environment=event.environment,
			kind=event.kind,
			contract_version=event.contract_version,
			payload=payload,
		)
	)
	db.add(
		OutboxEvent(
			event_id=event_id,
			destination=DESTINATION,
			event_type="telemetry.accepted",
			schema_version="1.0",
		)
	)
	db.flush()
	return TelemetryIngestEventResult(
		idempotency_key=key,
		event_id=event_id,
		disposition="accepted",
	)
