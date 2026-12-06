"""Telemetry ingestion and strict outbox admission control."""

from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.telemetry import OutboxEvent, TelemetryEventKey
from app.repositories.telemetry import (
	DESTINATION,
	acquire_ingestion_admission_lock,
	persist,
)
from app.schemas.telemetry import TelemetryBatch, TelemetryIngestResponse
from app.services.telemetry_auth import authenticate
from app.services.telemetry_normalization import normalize_event


class IngestionBackpressureError(Exception):
	pass


def ingest(
	db: Session,
	authorization: str,
	batch: TelemetryBatch,
) -> TelemetryIngestResponse:
	try:
		principal = authenticate(db, authorization, datetime.now(timezone.utc))
		received_at = datetime.now(timezone.utc)
		events = [
			normalize_event(principal, event, received_at)
			for event in batch.events
		]
		idempotency_keys = [
			event.idempotency_key for event in batch.events
		]

		acquire_ingestion_admission_lock(db)
		existing_keys = set(
			db.scalars(
				select(TelemetryEventKey.idempotency_key).where(
					TelemetryEventKey.service_id == principal.service_id,
					TelemetryEventKey.idempotency_key.in_(idempotency_keys),
				)
			)
		)
		new_event_count = len(events) - len(existing_keys)
		outstanding_count = db.scalar(
			select(func.count(OutboxEvent.id)).where(
				OutboxEvent.destination == DESTINATION,
				OutboxEvent.state.in_(("pending", "leased", "published")),
			)
		) or 0
		if (
			new_event_count > 0
			and outstanding_count + new_event_count
			> settings.TELEMETRY_PENDING_OUTBOX_LIMIT
		):
			raise IngestionBackpressureError()

		results = [
			persist(db, event, principal, idempotency_key)
			for event, idempotency_key in zip(
				events,
				idempotency_keys,
				strict=True,
			)
		]
		accepted_count = sum(
			result.disposition == "accepted" for result in results
		)
		duplicate_count = len(results) - accepted_count
		response = TelemetryIngestResponse(
			submitted_count=len(results),
			accepted_count=accepted_count,
			duplicate_count=duplicate_count,
			results=results,
		)
		db.commit()
		return response
	finally:
		if db.in_transaction():
			db.rollback()
