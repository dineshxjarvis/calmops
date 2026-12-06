"""Idempotent telemetry stream processing and quarantine."""

import json
import re
from datetime import datetime, timezone
from collections.abc import Mapping
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.integrations.redis_streams import StreamEntry
from app.models.telemetry import (
	OutboxEvent,
	StreamQuarantine,
	TelemetryEvent,
	TelemetryEventKey,
)
from app.repositories.outbox import mark_processed
from app.integrations.redis_streams import RedisStreams

_PAYLOAD_DIGEST = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


def _canonical_payload(value: Mapping[str, object]) -> str:
	return json.dumps(
		value,
		sort_keys=True,
		separators=(",", ":"),
		ensure_ascii=False,
		allow_nan=False,
	)


def _quarantine(
	db: Session,
	stream_entry: StreamEntry,
	consumer_group: str,
	error_code: str,
	*,
	event_id: UUID | None = None,
	payload_digest: str | None = None,
) -> None:
	safe_digest = (
		payload_digest
		if isinstance(payload_digest, str)
		and _PAYLOAD_DIGEST.fullmatch(payload_digest)
		else None
	)
	db.execute(
		insert(StreamQuarantine)
		.values(
			stream_name=stream_entry.stream,
			consumer_group=consumer_group,
			stream_entry_id=stream_entry.entry_id,
			event_id=event_id,
			payload_digest=safe_digest,
			error_code=error_code,
		)
		.on_conflict_do_nothing(
			constraint="uq_stream_quarantine_entry",
		)
	)


def process_stream_entry(
	db: Session,
	stream_entry: StreamEntry,
	consumer_group: str,
	now: datetime | None = None,
) -> bool:
	evaluated_at = now or datetime.now(timezone.utc)
	event_id: UUID | None = None
	payload_digest: str | None = None
	try:
		event_id = UUID(stream_entry.event_id)
		envelope = stream_entry.payload
		if not isinstance(envelope, Mapping):
			raise ValueError("invalid telemetry envelope")
		inner_event_id = UUID(str(envelope.get("event_id", "")))
		payload_digest = envelope.get("payload_digest")
		payload = envelope.get("payload")
		if (
			inner_event_id != event_id
			or not isinstance(payload_digest, str)
			or _PAYLOAD_DIGEST.fullmatch(payload_digest) is None
			or not isinstance(payload, dict)
		):
			raise ValueError("invalid telemetry envelope")
	except (AttributeError, TypeError, ValueError):
		_quarantine(
			db,
			stream_entry,
			consumer_group,
			"malformed_stream_entry",
			payload_digest=payload_digest,
		)
		return False

	row = db.execute(
		select(
			TelemetryEventKey.payload_digest,
			TelemetryEventKey.event_time,
			TelemetryEventKey.service_id,
			TelemetryEventKey.tenant_id,
			TelemetryEventKey.credential_id,
			TelemetryEvent.payload,
			TelemetryEvent.event_time,
			TelemetryEvent.service_id,
			TelemetryEvent.tenant_id,
			TelemetryEvent.credential_id,
			OutboxEvent.destination,
		)
		.join(
			TelemetryEvent,
			TelemetryEvent.event_id == TelemetryEventKey.event_id,
		)
		.join(
			OutboxEvent,
			OutboxEvent.event_id == TelemetryEventKey.event_id,
		)
		.where(
			TelemetryEventKey.event_id == event_id,
			OutboxEvent.destination == stream_entry.stream,
		)
	).one_or_none()
	if row is None:
		_quarantine(
			db,
			stream_entry,
			consumer_group,
			"authoritative_event_missing",
			payload_digest=payload_digest,
		)
		return False

	if row[0] != payload_digest:
		_quarantine(
			db,
			stream_entry,
			consumer_group,
			"stream_payload_digest_mismatch",
			event_id=event_id,
			payload_digest=payload_digest,
		)
		return False
	if row[1:5] != row[6:10]:
		_quarantine(
			db,
			stream_entry,
			consumer_group,
			"authoritative_event_identity_mismatch",
			event_id=event_id,
			payload_digest=payload_digest,
		)
		return False
	try:
		payload_matches = _canonical_payload(payload) == _canonical_payload(
			row[5]
		)
	except (TypeError, ValueError):
		payload_matches = False
	if not payload_matches:
		_quarantine(
			db,
			stream_entry,
			consumer_group,
			"stream_payload_mismatch",
			event_id=event_id,
			payload_digest=payload_digest,
		)
		return False

	mark_processed(
		db,
		event_id,
		stream_entry.stream,
		stream_entry.entry_id,
		evaluated_at,
	)
	return True


async def consume_batch(
	db: Session,
	streams: RedisStreams,
	stream: str,
	group: str,
	consumer: str,
	count: int = 100,
	block_ms: int = 1000,
) -> tuple[int, int]:
	await streams.create_consumer_group(stream, group)
	entries = await streams.read_group(
		stream,
		group,
		consumer,
		count=count,
		block_ms=block_ms,
	)
	return await _process_and_ack(db, streams, stream, group, entries)


async def consume_recovered_batch(
	db: Session,
	streams: RedisStreams,
	stream: str,
	group: str,
	consumer: str,
	start_id: str = "0-0",
	min_idle_ms: int = 60_000,
	count: int = 100,
) -> tuple[int, int, str]:
	await streams.create_consumer_group(stream, group)
	batch = await streams.recover_abandoned(
		stream,
		group,
		consumer,
		min_idle_ms=min_idle_ms,
		start_id=start_id,
		count=count,
	)
	processed, quarantined = await _process_and_ack(
		db,
		streams,
		stream,
		group,
		batch.entries,
	)
	return processed, quarantined, batch.next_start_id


async def _process_and_ack(
	db: Session,
	streams: RedisStreams,
	stream: str,
	group: str,
	entries: tuple[StreamEntry, ...],
) -> tuple[int, int]:
	processed = 0
	quarantined = 0
	acked: list[str] = []
	for entry in entries:
		success = process_stream_entry(db, entry, group)
		db.commit()
		if success:
			processed += 1
		else:
			quarantined += 1
		acked.append(entry.entry_id)
	if acked:
		await streams.acknowledge(stream, group, *acked)
	return processed, quarantined
