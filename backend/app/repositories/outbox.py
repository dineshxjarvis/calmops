"""Transactional outbox claiming and fenced state updates."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models.telemetry import (
	OutboxAttempt,
	OutboxEvent,
	ProcessingReceipt,
	StreamQuarantine,
	TelemetryEvent,
	TelemetryEventKey,
)


@dataclass(frozen=True, slots=True)
class ClaimedOutboxEvent:
	outbox_id: UUID
	event_id: UUID
	destination: str
	lease_owner: UUID
	lease_generation: int
	attempt_count: int
	payload_digest: str
	payload: dict[str, object]


@dataclass(frozen=True, slots=True)
class ReconciliationCandidate:
	outbox_id: UUID
	event_id: UUID
	destination: str
	lease_generation: int
	attempt_count: int
	payload_digest: str
	payload: dict[str, object]
	started_at: datetime
	next_retry_at: datetime


def claim_pending(
	db: Session,
	owner: UUID,
	now: datetime,
	lease_expires_at: datetime,
	batch_size: int,
	destination: str,
) -> tuple[ClaimedOutboxEvent, ...]:
	if batch_size < 1:
		raise ValueError("batch_size must be positive")
	rows = db.scalars(
		select(OutboxEvent)
		.where(
			OutboxEvent.destination == destination,
			(
				(
					(OutboxEvent.state == "pending")
					& (OutboxEvent.available_at <= now)
				)
				| (
					(OutboxEvent.state == "leased")
					& (OutboxEvent.lease_expires_at.is_not(None))
					& (OutboxEvent.lease_expires_at <= now)
				)
			),
		)
		.order_by(OutboxEvent.available_at, OutboxEvent.id)
		.limit(batch_size)
		.with_for_update(skip_locked=True)
	)
	outbox_rows = tuple(rows)
	claimed: list[ClaimedOutboxEvent] = []
	for outbox in outbox_rows:
		generation = outbox.lease_generation + 1
		outbox.state = "leased"
		outbox.lease_owner = owner
		outbox.lease_generation = generation
		outbox.lease_expires_at = lease_expires_at
		outbox.attempt_count += 1
		outbox.last_error_code = None
		db.flush()

		row = db.execute(
			select(TelemetryEventKey.payload_digest, TelemetryEvent.payload)
			.outerjoin(
				TelemetryEvent,
				TelemetryEvent.event_id == TelemetryEventKey.event_id,
			)
			.where(TelemetryEventKey.event_id == outbox.event_id)
		).first()
		if row is None or row[1] is None:
			outbox.state = "dead"
			outbox.lease_owner = None
			outbox.lease_expires_at = None
			outbox.last_error_code = "authoritative_payload_missing"
			outbox.updated_at = now
			db.execute(
				insert(StreamQuarantine)
				.values(
					stream_name=outbox.destination,
					consumer_group="calmops-outbox-publisher",
					stream_entry_id=f"outbox:{outbox.id}:missing-payload",
					event_id=outbox.event_id if row is not None else None,
					payload_digest=row[0] if row is not None else None,
					error_code="authoritative_payload_missing",
				)
				.on_conflict_do_nothing(
					constraint="uq_stream_quarantine_entry",
				)
			)
			continue
		payload_digest, payload = row
		claimed.append(
			ClaimedOutboxEvent(
				outbox_id=outbox.id,
				event_id=outbox.event_id,
				destination=outbox.destination,
				lease_owner=owner,
				lease_generation=generation,
				attempt_count=outbox.attempt_count,
				payload_digest=payload_digest,
				payload=dict(payload),
			)
		)
	return tuple(claimed)


def mark_published(
	db: Session,
	claimed: ClaimedOutboxEvent,
	stream_entry_id: str,
	now: datetime,
	reconcile_at: datetime,
) -> bool:
	result = db.execute(
		update(OutboxEvent)
		.where(
			OutboxEvent.id == claimed.outbox_id,
			OutboxEvent.state == "leased",
			OutboxEvent.lease_owner == claimed.lease_owner,
			OutboxEvent.lease_generation == claimed.lease_generation,
		)
		.values(
			state="published",
			stream_entry_id=stream_entry_id,
			published_at=now,
			available_at=reconcile_at,
			lease_owner=None,
			lease_expires_at=None,
			last_error_code=None,
			updated_at=now,
		)
	)
	if result.rowcount != 1:
		row = db.execute(
			select(OutboxEvent.state, OutboxEvent.lease_generation).where(
				OutboxEvent.id == claimed.outbox_id
			)
		).one_or_none()
		receipt_exists = db.scalar(
			select(ProcessingReceipt.id).where(
				ProcessingReceipt.event_id == claimed.event_id
			)
		)
		if (
			row is None
			or row.state != "processed"
			or row.lease_generation != claimed.lease_generation
			or receipt_exists is None
		):
			return False
		db.execute(
			update(OutboxEvent)
			.where(
				OutboxEvent.id == claimed.outbox_id,
				OutboxEvent.state == "processed",
				OutboxEvent.lease_generation == claimed.lease_generation,
			)
			.values(
				stream_entry_id=stream_entry_id,
				updated_at=now,
			)
		)
	db.execute(
		insert(OutboxAttempt)
		.values(
			outbox_event_id=claimed.outbox_id,
			lease_generation=claimed.lease_generation,
			started_at=now,
			completed_at=now,
			outcome="published",
			stream_entry_id=stream_entry_id,
		)
	)
	return True


def mark_publish_failure(
	db: Session,
	claimed: ClaimedOutboxEvent,
	now: datetime,
	error_code: str,
	retry_at: datetime | None,
	terminal: bool = False,
) -> bool:
	if terminal:
		values = {
			"state": "dead",
			"lease_owner": None,
			"lease_expires_at": None,
			"last_error_code": error_code,
			"updated_at": now,
		}
	elif retry_at is None:
		values = {
			"state": "leased",
			"lease_owner": claimed.lease_owner,
			"lease_expires_at": now,
			"last_error_code": error_code,
			"updated_at": now,
		}
	else:
		values = {
			"state": "pending",
			"lease_owner": None,
			"lease_expires_at": None,
			"available_at": retry_at,
			"last_error_code": error_code,
			"updated_at": now,
		}
	result = db.execute(
		update(OutboxEvent)
		.where(
			OutboxEvent.id == claimed.outbox_id,
			OutboxEvent.state == "leased",
			OutboxEvent.lease_owner == claimed.lease_owner,
			OutboxEvent.lease_generation == claimed.lease_generation,
		)
		.values(**values)
	)
	if result.rowcount != 1:
		return False
	db.execute(
		insert(OutboxAttempt)
		.values(
			outbox_event_id=claimed.outbox_id,
			lease_generation=claimed.lease_generation,
			started_at=now,
			completed_at=now,
			outcome="dead" if terminal else "failed",
			error_code=error_code,
			stream_entry_id=None,
		)
	)
	if terminal:
		db.execute(
			insert(StreamQuarantine)
			.values(
				stream_name=claimed.destination,
				consumer_group="calmops-outbox-publisher",
				stream_entry_id=(
					f"outbox:{claimed.outbox_id}:"
					f"{claimed.lease_generation}"
				),
				event_id=claimed.event_id,
				payload_digest=claimed.payload_digest,
				error_code=error_code,
			)
			.on_conflict_do_nothing(
				constraint="uq_stream_quarantine_entry",
			)
		)
	return True


def mark_processed(
	db: Session,
	event_id: UUID,
	destination: str,
	stream_entry_id: str,
	now: datetime,
) -> bool:
	result = db.execute(
		insert(ProcessingReceipt)
		.values(
			event_id=event_id,
			processor_name="calmops-telemetry-consumer",
			processor_version="1",
			completed_at=now,
			stream_entry_id=stream_entry_id,
		)
		.on_conflict_do_nothing(
			constraint="uq_processing_receipt_identity",
		)
	)
	inserted_receipt = result.rowcount == 1

	db.execute(
		update(OutboxEvent)
		.where(
			OutboxEvent.event_id == event_id,
			OutboxEvent.destination == destination,
			OutboxEvent.state.in_(
				("pending", "leased", "published", "dead")
			),
		)
		.values(
			state="processed",
			processed_at=now,
			lease_owner=None,
			lease_expires_at=None,
			last_error_code=None,
			updated_at=now,
		)
	)
	return inserted_receipt


def mark_republished(
	db: Session,
	outbox_id: UUID,
	event_id: UUID,
	lease_generation: int,
	stream_entry_id: str,
	now: datetime,
	started_at: datetime,
	next_retry_at: datetime,
) -> bool:
	result = db.execute(
		update(OutboxEvent)
		.where(
			OutboxEvent.id == outbox_id,
			OutboxEvent.event_id == event_id,
			OutboxEvent.state == "published",
			OutboxEvent.lease_generation == lease_generation,
		)
		.values(
			stream_entry_id=stream_entry_id,
			published_at=now,
			available_at=next_retry_at,
			last_error_code=None,
			updated_at=now,
		)
	)
	if result.rowcount != 1:
		row = db.execute(
			select(OutboxEvent.state, OutboxEvent.lease_generation).where(
				OutboxEvent.id == outbox_id
			)
		).one_or_none()
		receipt_exists = db.scalar(
			select(ProcessingReceipt.id).where(
				ProcessingReceipt.event_id == event_id
			)
		)
		if (
			row is None
			or row.state != "processed"
			or row.lease_generation != lease_generation
			or receipt_exists is None
		):
			return False
		db.execute(
			update(OutboxEvent)
			.where(
				OutboxEvent.id == outbox_id,
				OutboxEvent.state == "processed",
				OutboxEvent.lease_generation == lease_generation,
			)
			.values(
				stream_entry_id=stream_entry_id,
				updated_at=now,
			)
		)
	db.execute(
		insert(OutboxAttempt)
		.values(
			outbox_event_id=outbox_id,
			lease_generation=lease_generation,
			started_at=started_at,
			completed_at=now,
			outcome="published",
			stream_entry_id=stream_entry_id,
		)
	)
	return True


def mark_republish_failure(
	db: Session,
	outbox_id: UUID,
	event_id: UUID,
	lease_generation: int,
	now: datetime,
	error_code: str,
	payload_digest: str | None,
	destination: str,
	started_at: datetime,
	retry_at: datetime,
	terminal: bool = False,
) -> bool:
	values = {
		"available_at": retry_at,
		"last_error_code": error_code,
		"updated_at": now,
	}
	if terminal:
		values["state"] = "dead"
	result = db.execute(
		update(OutboxEvent)
		.where(
			OutboxEvent.id == outbox_id,
			OutboxEvent.event_id == event_id,
			OutboxEvent.state == "published",
			OutboxEvent.lease_generation == lease_generation,
		)
		.values(**values)
	)
	if result.rowcount != 1:
		return False
	db.execute(
		insert(OutboxAttempt)
		.values(
			outbox_event_id=outbox_id,
			lease_generation=lease_generation,
			started_at=started_at,
			completed_at=now,
			outcome="dead" if terminal else "failed",
			error_code=error_code,
			stream_entry_id=None,
		)
	)
	if terminal:
		db.execute(
			insert(StreamQuarantine)
			.values(
				stream_name=destination,
				consumer_group="calmops-outbox-reconciler",
				stream_entry_id=f"outbox:{outbox_id}:{lease_generation}",
				event_id=event_id,
				payload_digest=payload_digest,
				error_code=error_code,
			)
			.on_conflict_do_nothing(
				constraint="uq_stream_quarantine_entry",
			)
		)
	return True
