"""Stale lease and poison-message reconciliation."""

from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.redis import RedisIntegrationError
from app.integrations.redis_streams import (
	RedisEvent,
	RedisPublicationOutcomeUnknown,
	RedisStreams,
)
from app.models.telemetry import (
	OutboxAttempt,
	OutboxEvent,
	ProcessingReceipt,
	StreamQuarantine,
	TelemetryEvent,
	TelemetryEventKey,
)
from app.repositories.outbox import (
	ReconciliationCandidate,
	mark_republish_failure,
	mark_republished,
)
from app.services.retry import (
	MAX_BACKOFF_SECONDS,
	RECONCILIATION_BASE_BACKOFF_SECONDS,
	exponential_backoff_delay,
)

MAX_RECONCILE_BACKOFF_SECONDS = MAX_BACKOFF_SECONDS
RECONCILE_BASE_BACKOFF_SECONDS = RECONCILIATION_BASE_BACKOFF_SECONDS
MAX_RECONCILE_ATTEMPTS = 10
DESTINATION = "calmops:telemetry"


def _retry_delay_seconds(
	attempt_count: int,
	random_source: Callable[[float, float], float] | None = None,
) -> float:
	return exponential_backoff_delay(
		attempt_count,
		RECONCILE_BASE_BACKOFF_SECONDS,
		MAX_RECONCILE_BACKOFF_SECONDS,
		random_source,
	)


def _quarantine_outbox(
	db: Session,
	outbox: OutboxEvent,
	error_code: str,
	payload_digest: str | None,
	consumer_group: str,
	include_event_id: bool = True,
) -> None:
	db.execute(
		insert(StreamQuarantine)
		.values(
			stream_name=outbox.destination,
			consumer_group=consumer_group,
			stream_entry_id=f"outbox:{outbox.id}:terminal",
			event_id=outbox.event_id if include_event_id else None,
			payload_digest=payload_digest,
			error_code=error_code,
		)
		.on_conflict_do_nothing(
			constraint="uq_stream_quarantine_entry",
		)
	)


def recover_stale_leases(
	db: Session,
	now: datetime,
	max_attempts: int,
	max_attempts_error: str = "retry_exhausted",
	destination: str = DESTINATION,
	random_source: Callable[[float, float], float] | None = None,
) -> tuple[int, int]:
	if max_attempts < 1:
		raise ValueError("max_attempts must be positive")
	if db.in_transaction():
		raise RuntimeError(
			"Lease recovery requires a session with no active transaction."
		)

	recovered = 0
	quarantined = 0
	with db.begin():
		stale = tuple(
			db.scalars(
				select(OutboxEvent)
				.where(
					OutboxEvent.destination == destination,
					OutboxEvent.state == "leased",
					OutboxEvent.lease_expires_at.is_not(None),
					OutboxEvent.lease_expires_at <= now,
				)
				.order_by(OutboxEvent.lease_expires_at, OutboxEvent.id)
				.with_for_update(skip_locked=True)
			)
		)
		for outbox in stale:
			started_at = min(outbox.updated_at, now)
			is_terminal = outbox.attempt_count >= max_attempts
			error_code = max_attempts_error if is_terminal else None
			outbox.lease_owner = None
			outbox.lease_expires_at = None
			if is_terminal:
				outbox.state = "dead"
				outbox.last_error_code = max_attempts_error
				_quarantine_outbox(
					db,
					outbox,
					max_attempts_error,
					None,
					"calmops-telemetry-consumer",
				)
				quarantined += 1
			else:
				outbox.state = "pending"
				outbox.available_at = now + timedelta(
					seconds=exponential_backoff_delay(
						outbox.attempt_count,
						base_seconds=1.0,
						cap_seconds=MAX_RECONCILE_BACKOFF_SECONDS,
						random_source=random_source,
					)
				)
				recovered += 1
			outbox.updated_at = now
			db.execute(
				insert(OutboxAttempt)
				.values(
					outbox_event_id=outbox.id,
					lease_generation=outbox.lease_generation,
					started_at=started_at,
					completed_at=now,
					outcome="dead" if is_terminal else "lease_expired",
					error_code=error_code,
					stream_entry_id=None,
				)
				.on_conflict_do_nothing(
					constraint="uq_outbox_attempt_generation",
				)
			)
	return recovered, quarantined


async def recover_published_events(
	db: Session,
	streams: RedisStreams,
	stream: str,
	now: datetime,
	batch_size: int = 100,
	random_source: Callable[[float, float], float] | None = None,
) -> int:
	if batch_size < 1:
		raise ValueError("batch_size must be positive")
	if db.in_transaction():
		raise RuntimeError(
			"Published-event reconciliation requires a session with no active transaction."
		)

	candidates: list[ReconciliationCandidate] = []
	with db.begin():
		published = tuple(
			db.scalars(
				select(OutboxEvent)
				.where(
					OutboxEvent.destination == stream,
					OutboxEvent.state == "published",
					OutboxEvent.available_at <= now,
				)
				.order_by(OutboxEvent.available_at, OutboxEvent.id)
				.limit(batch_size)
				.with_for_update(skip_locked=True)
			)
		)
		for outbox in published:
			receipt = db.scalar(
				select(ProcessingReceipt).where(
					ProcessingReceipt.event_id == outbox.event_id
				)
			)
			if receipt is not None:
				outbox.state = "processed"
				outbox.processed_at = receipt.completed_at
				outbox.updated_at = now
				continue

			row = db.execute(
				select(
					TelemetryEventKey.payload_digest,
					TelemetryEvent.payload,
				)
				.outerjoin(
					TelemetryEvent,
					TelemetryEvent.event_id == TelemetryEventKey.event_id,
				)
				.where(TelemetryEventKey.event_id == outbox.event_id)
			).one_or_none()
			if row is None or row[1] is None:
				outbox.state = "dead"
				outbox.last_error_code = "authoritative_payload_missing"
				outbox.updated_at = now
				_quarantine_outbox(
					db,
					outbox,
					"authoritative_payload_missing",
					row[0] if row is not None else None,
					"calmops-outbox-reconciler",
					include_event_id=row is not None,
				)
				continue

			if outbox.attempt_count >= MAX_RECONCILE_ATTEMPTS:
				outbox.state = "dead"
				outbox.last_error_code = "retry_exhausted"
				outbox.updated_at = now
				_quarantine_outbox(
					db,
					outbox,
					"retry_exhausted",
					row[0],
					"calmops-outbox-reconciler",
				)
				continue

			outbox.lease_generation += 1
			outbox.attempt_count += 1
			next_retry_at = now + timedelta(
				seconds=_retry_delay_seconds(
					outbox.attempt_count,
					random_source,
				)
			)
			outbox.available_at = next_retry_at
			outbox.updated_at = now
			candidates.append(
				ReconciliationCandidate(
					outbox_id=outbox.id,
					event_id=outbox.event_id,
					destination=outbox.destination,
					lease_generation=outbox.lease_generation,
					attempt_count=outbox.attempt_count,
					payload_digest=row[0],
					payload=dict(row[1]),
					started_at=now,
					next_retry_at=next_retry_at,
				)
			)

	if db.in_transaction():
		raise RuntimeError(
			"Reconciliation claim transaction remained open after commit."
		)

	republished = 0
	failures: list[RedisIntegrationError] = []
	for candidate in candidates:
		if db.in_transaction():
			raise RuntimeError(
				"Redis reconciliation cannot run inside a database transaction."
			)
		try:
			result = await streams.publish(
				stream,
				RedisEvent(
					event_id=str(candidate.event_id),
					payload={
						"event_id": str(candidate.event_id),
						"payload_digest": candidate.payload_digest,
						"payload": candidate.payload,
					},
				),
			)
		except RedisIntegrationError as error:
			error_code = (
				"redis_outcome_unknown"
				if isinstance(error, RedisPublicationOutcomeUnknown)
				else {
					"RedisAuthenticationError": "redis_authentication_failed",
					"RedisUnavailableError": "redis_unavailable",
					"RedisOperationError": "redis_operation_failed",
					"RedisCapacityError": "redis_capacity_exhausted",
				}.get(type(error).__name__, "redis_reconcile_failed")
			)
			failed_at = datetime.now(timezone.utc)
			with db.begin():
				mark_republish_failure(
					db,
					candidate.outbox_id,
					candidate.event_id,
					candidate.lease_generation,
					failed_at,
					error_code,
					candidate.payload_digest,
					candidate.destination,
					retry_at=candidate.next_retry_at,
					terminal=(
						candidate.attempt_count >= MAX_RECONCILE_ATTEMPTS
					),
					started_at=candidate.started_at,
				)
			failures.append(error)
			continue

		published_at = datetime.now(timezone.utc)
		with db.begin():
			if mark_republished(
				db,
				candidate.outbox_id,
				candidate.event_id,
				candidate.lease_generation,
				result.entry_id,
				published_at,
				candidate.started_at,
				candidate.next_retry_at,
			):
				republished += 1
	if failures:
		raise failures[0]
	return republished
