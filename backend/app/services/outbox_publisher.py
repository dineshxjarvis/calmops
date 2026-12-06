"""Transactional outbox publisher primitives."""

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from math import isfinite
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.redis import RedisIntegrationError
from app.integrations.redis_streams import (
	RedisPublicationOutcomeUnknown,
	RedisStreams,
	RedisEvent,
)
from app.repositories.outbox import (
	ClaimedOutboxEvent,
	claim_pending,
	mark_publish_failure,
	mark_published,
)
from app.services.retry import (
	MAX_BACKOFF_SECONDS as MAX_RETRY_BACKOFF_SECONDS,
	RECONCILIATION_BASE_BACKOFF_SECONDS,
	exponential_backoff_delay,
)


DESTINATION = "calmops:telemetry"
MAX_ATTEMPTS = 10
MAX_BACKOFF_SECONDS = MAX_RETRY_BACKOFF_SECONDS


def _retry_at(
	event: ClaimedOutboxEvent,
	now: datetime,
	base_backoff_seconds: float,
	random_source: Callable[[float, float], float] | None = None,
) -> datetime | None:
	if event.attempt_count >= MAX_ATTEMPTS:
		return None
	delay = exponential_backoff_delay(
		event.attempt_count,
		min(base_backoff_seconds, MAX_BACKOFF_SECONDS),
		MAX_BACKOFF_SECONDS,
		random_source,
	)
	return now + timedelta(seconds=delay)


def _reconciliation_at(
	attempt_count: int,
	now: datetime,
	random_source: Callable[[float, float], float] | None = None,
) -> datetime:
	delay = exponential_backoff_delay(
		attempt_count,
		RECONCILIATION_BASE_BACKOFF_SECONDS,
		MAX_BACKOFF_SECONDS,
		random_source,
	)
	return now + timedelta(seconds=delay)


async def publish_claimed_batch(
	db: Session,
	streams: RedisStreams,
	owner: UUID,
	now: datetime,
	lease_seconds: int = 30,
	batch_size: int = 100,
	base_backoff_seconds: float = 1.0,
	destination: str = DESTINATION,
	random_source: Callable[[float, float], float] | None = None,
) -> tuple[ClaimedOutboxEvent, ...]:
	if lease_seconds < 1:
		raise ValueError("lease_seconds must be positive")
	if batch_size < 1:
		raise ValueError("batch_size must be positive")
	if not isfinite(base_backoff_seconds) or base_backoff_seconds <= 0:
		raise ValueError("base_backoff_seconds must be finite and positive")
	lease_expires_at = now + timedelta(seconds=lease_seconds)

	if db.in_transaction():
		raise RuntimeError(
			"Publisher requires a session with no active database transaction."
		)
	with db.begin():
		claimed = claim_pending(
			db,
			owner,
			now,
			lease_expires_at,
			batch_size,
			destination,
		)
	if db.in_transaction():
		raise RuntimeError("Outbox lease transaction remained open after commit.")

	for event in claimed:
		if db.in_transaction():
			raise RuntimeError(
				"Redis publication cannot run inside a database transaction."
			)
		try:
			published = await streams.publish(
				event.destination,
				RedisEvent(
					event_id=str(event.event_id),
					payload={
						"event_id": str(event.event_id),
						"payload_digest": event.payload_digest,
						"payload": event.payload,
					},
				),
			)
		except RedisPublicationOutcomeUnknown:
			error_code = "redis_outcome_unknown"
		except RedisIntegrationError as error:
			error_code = {
				"RedisAuthenticationError": "redis_authentication_failed",
				"RedisUnavailableError": "redis_unavailable",
				"RedisOperationError": "redis_operation_failed",
				"RedisCapacityError": "redis_capacity_exhausted",
			}.get(type(error).__name__, "redis_publish_failed")
		else:
			published_at = datetime.now(timezone.utc)
			with db.begin():
				mark_published(
					db,
					event,
					published.entry_id,
					published_at,
					_reconciliation_at(
						event.attempt_count,
						published_at,
						random_source,
					),
				)
			continue

		failed_at = datetime.now(timezone.utc)
		retry_at = _retry_at(
			event,
			failed_at,
			base_backoff_seconds,
			random_source,
		)
		with db.begin():
			mark_publish_failure(
				db,
				event,
				failed_at,
				error_code,
				retry_at,
				terminal=retry_at is None,
			)
	return claimed
