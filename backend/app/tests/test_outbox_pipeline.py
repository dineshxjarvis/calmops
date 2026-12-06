import asyncio
import math
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.orm import Session

from app.core.redis import RedisUnavailableError
from app.integrations.redis_streams import (
	ClaimedBatch,
	PublishedEvent,
	StreamEntry,
)
from app.models.service import Service
from app.models.service_api_key import ServiceAPIKey
from app.models.telemetry import (
	OutboxAttempt,
	OutboxEvent,
	ProcessingReceipt,
	StreamQuarantine,
	TelemetryEvent,
	TelemetryEventKey,
)
from app.repositories.outbox import (
	ClaimedOutboxEvent,
	claim_pending,
	mark_published,
	mark_republished,
)
from app.services.reconciliation import (
	recover_published_events,
	recover_stale_leases,
)
from app.services.outbox_publisher import publish_claimed_batch
from app.services import telemetry_processing
from app.services.telemetry_processing import process_stream_entry
from app.services.retry import exponential_backoff_delay


def _seed_published_event(
	db_session: Session,
) -> tuple[Service, ServiceAPIKey, TelemetryEventKey, OutboxEvent]:
	service = Service(
		name=f"pipeline-{uuid.uuid4()}",
		environment="test",
		is_active=True,
	)
	db_session.add(service)
	db_session.flush()
	credential = ServiceAPIKey(
		public_key_id=f"{uuid.uuid4().hex[:32]}",
		service_id=service.id,
		tenant_id=service.tenant_id,
		verifier_hash="sha256:" + "0" * 64,
	)
	db_session.add(credential)
	db_session.flush()
	now = datetime.now(timezone.utc)
	event_key = TelemetryEventKey(
		event_id=uuid.uuid4(),
		service_id=service.id,
		tenant_id=service.tenant_id,
		credential_id=credential.id,
		idempotency_key=f"pipeline-{uuid.uuid4().hex}",
		payload_digest="a" * 64,
		canonicalization_version="2",
		event_time=now,
		received_at=now,
	)
	db_session.add(event_key)
	db_session.flush()
	event = TelemetryEvent(
		event_id=event_key.event_id,
		event_time=now,
		service_id=service.id,
		tenant_id=service.tenant_id,
		credential_id=credential.id,
		environment="test",
		received_at=now,
		kind="log",
		contract_version="1.0",
		payload={"ok": True},
	)
	db_session.add(event)
	outbox = OutboxEvent(
		event_id=event_key.event_id,
		destination="calmops:telemetry",
		event_type="telemetry.accepted",
		schema_version="1.0",
		state="published",
		published_at=now,
	)
	db_session.add(outbox)
	db_session.flush()
	return service, credential, event_key, outbox


def test_processing_receipt_is_idempotent_and_acknowledges_outbox(
	db_session: Session,
) -> None:
	_, _, event_key, outbox = _seed_published_event(db_session)
	entry = StreamEntry(
		stream="calmops:telemetry",
		entry_id="1700000000000-0",
		event_id=str(event_key.event_id),
		payload={
			"event_id": str(event_key.event_id),
			"payload_digest": event_key.payload_digest,
			"payload": {"ok": True},
		},
	)

	assert process_stream_entry(db_session, entry, "test-consumer") is True
	assert process_stream_entry(db_session, entry, "test-consumer") is True
	db_session.refresh(outbox)
	assert outbox.state == "processed"
	assert outbox.processed_at is not None
	receipt_count = sum(
		1
		for _ in db_session.query(ProcessingReceipt)
		.filter(ProcessingReceipt.event_id == event_key.event_id)
		.all()
	)
	assert receipt_count == 1


def test_processing_before_publication_outcome_cannot_strand_outbox(
	db_session: Session,
) -> None:
	_, _, event_key, outbox = _seed_published_event(db_session)
	owner = uuid.uuid4()
	outbox.state = "leased"
	outbox.lease_owner = owner
	outbox.lease_generation = 3
	outbox.lease_expires_at = datetime.now(timezone.utc) + timedelta(seconds=30)
	db_session.flush()
	entry = StreamEntry(
		stream=outbox.destination,
		entry_id="1700000000010-0",
		event_id=str(event_key.event_id),
		payload={
			"event_id": str(event_key.event_id),
			"payload_digest": event_key.payload_digest,
			"payload": {"ok": True},
		},
	)

	assert process_stream_entry(db_session, entry, "test-consumer") is True
	db_session.commit()
	claimed = ClaimedOutboxEvent(
		outbox_id=outbox.id,
		event_id=event_key.event_id,
		destination=outbox.destination,
		lease_owner=owner,
		lease_generation=3,
		attempt_count=1,
		payload_digest=event_key.payload_digest,
		payload={"ok": True},
	)
	assert mark_published(
		db_session,
		claimed,
		"1700000000011-0",
		datetime.now(timezone.utc),
		datetime.now(timezone.utc) + timedelta(seconds=30),
	)
	db_session.commit()

	db_session.refresh(outbox)
	assert outbox.state == "processed"
	assert db_session.query(OutboxAttempt).filter(
		OutboxAttempt.outbox_event_id == outbox.id,
		OutboxAttempt.outcome == "published",
	).count() == 1


def test_malformed_and_digest_mismatched_entries_are_quarantined(
	db_session: Session,
) -> None:
	entry = StreamEntry(
		stream="calmops:telemetry",
		entry_id="1700000000001-0",
		event_id="not-a-uuid",
		payload={"payload": {}},
	)
	assert process_stream_entry(db_session, entry, "test-consumer") is False
	quarantine = db_session.query(StreamQuarantine).filter(
		StreamQuarantine.stream_entry_id == entry.entry_id
	).one()
	assert quarantine.error_code == "malformed_stream_entry"

	_, _, event_key, _ = _seed_published_event(db_session)
	mismatch = StreamEntry(
		stream="calmops:telemetry",
		entry_id="1700000000002-0",
		event_id=str(event_key.event_id),
		payload={
			"event_id": str(event_key.event_id),
			"payload_digest": "b" * 64,
			"payload": {"ok": True},
		},
	)
	assert process_stream_entry(db_session, mismatch, "test-consumer") is False
	assert db_session.query(StreamQuarantine).filter(
		StreamQuarantine.stream_entry_id == mismatch.entry_id
	).count() == 1


def test_stream_identity_payload_and_digest_are_authoritative(
	db_session: Session,
) -> None:
	_, _, event_key, _ = _seed_published_event(db_session)
	bad_entries = (
		StreamEntry(
			stream="calmops:telemetry",
			entry_id="1700000000007-0",
			event_id=str(event_key.event_id),
			payload={
				"event_id": str(uuid.uuid4()),
				"payload_digest": event_key.payload_digest,
				"payload": {"ok": True},
			},
		),
		StreamEntry(
			stream="calmops:telemetry",
			entry_id="1700000000008-0",
			event_id=str(event_key.event_id),
			payload={
				"event_id": str(event_key.event_id),
				"payload_digest": event_key.payload_digest,
				"payload": {"ok": False},
			},
		),
		StreamEntry(
			stream="calmops:telemetry",
			entry_id="1700000000009-0",
			event_id=str(event_key.event_id),
			payload={
				"event_id": str(event_key.event_id),
				"payload_digest": "not-a-digest",
				"payload": {"ok": True},
			},
		),
	)
	for entry in bad_entries:
		assert process_stream_entry(db_session, entry, "test-consumer") is False

	quarantines = {
		row.stream_entry_id: row
		for row in db_session.query(StreamQuarantine)
		.filter(
			StreamQuarantine.stream_entry_id.in_(
				entry.entry_id for entry in bad_entries
			)
		)
	}
	assert len(quarantines) == 3
	assert quarantines[bad_entries[0].entry_id].error_code == (
		"malformed_stream_entry"
	)
	assert quarantines[bad_entries[1].entry_id].error_code == (
		"stream_payload_mismatch"
	)
	assert quarantines[bad_entries[2].entry_id].payload_digest is None


def test_invalid_stream_entry_does_not_block_valid_neighbour(
	db_session: Session,
) -> None:
	_, _, event_key, outbox = _seed_published_event(db_session)
	invalid = StreamEntry(
		stream=outbox.destination,
		entry_id="1700000000012-0",
		event_id=str(event_key.event_id),
		payload={
			"event_id": str(event_key.event_id),
			"payload_digest": event_key.payload_digest,
			"payload": {"value": math.nan},
		},
	)
	valid = StreamEntry(
		stream=outbox.destination,
		entry_id="1700000000013-0",
		event_id=str(event_key.event_id),
		payload={
			"event_id": str(event_key.event_id),
			"payload_digest": event_key.payload_digest,
			"payload": {"ok": True},
		},
	)

	class FakeStreams:
		async def acknowledge(self, stream, group, *entry_ids):
			assert stream == outbox.destination
			assert entry_ids == (invalid.entry_id, valid.entry_id)
			return len(entry_ids)

	processed, quarantined = asyncio.run(
		telemetry_processing._process_and_ack(
			db_session,
			FakeStreams(),
			outbox.destination,
			"test-consumer",
			(invalid, valid),
		)
	)

	assert (processed, quarantined) == (1, 1)
	assert db_session.query(ProcessingReceipt).filter(
		ProcessingReceipt.event_id == event_key.event_id
	).count() == 1
	assert db_session.query(StreamQuarantine).filter(
		StreamQuarantine.stream_entry_id == invalid.entry_id
	).count() == 1


def test_stale_lease_recovery_and_retry_exhaustion(
	db_session: Session,
) -> None:
	_, _, event_key, outbox = _seed_published_event(db_session)
	now = datetime.now(timezone.utc)
	outbox.state = "leased"
	outbox.lease_owner = uuid.uuid4()
	outbox.lease_generation = 1
	outbox.lease_expires_at = now - timedelta(seconds=1)
	outbox.attempt_count = 1
	db_session.flush()
	db_session.commit()
	recovered, quarantined = recover_stale_leases(
		db_session,
		now,
		max_attempts=10,
		random_source=lambda lower, upper: upper,
	)
	assert (recovered, quarantined) == (1, 0)
	db_session.refresh(outbox)
	assert outbox.state == "pending"
	assert outbox.lease_owner is None
	assert outbox.lease_expires_at is None
	assert outbox.available_at == now + timedelta(seconds=1)
	assert outbox.attempt_count == 1

	outbox.state = "leased"
	outbox.lease_owner = uuid.uuid4()
	outbox.lease_generation = 11
	outbox.lease_expires_at = now - timedelta(seconds=1)
	outbox.attempt_count = 10
	db_session.flush()
	db_session.commit()
	recovered, quarantined = recover_stale_leases(
		db_session,
		now,
		max_attempts=10,
	)
	assert (recovered, quarantined) == (0, 1)
	db_session.refresh(outbox)
	assert outbox.state == "dead"
	assert db_session.query(StreamQuarantine).filter(
		StreamQuarantine.event_id == event_key.event_id
	).count() == 1
	outcomes = {
		attempt.outcome
		for attempt in db_session.query(OutboxAttempt)
		.filter(OutboxAttempt.outbox_event_id == outbox.id)
	}
	assert outcomes == {"lease_expired", "dead"}


def test_recovery_backoff_is_capped_jittered_and_blocks_early_claim(
	db_session: Session,
) -> None:
	assert exponential_backoff_delay(
		1, 1.0, 300.0, random_source=lambda lower, upper: lower
	) == 0.5
	assert exponential_backoff_delay(
		5, 1.0, 300.0, random_source=lambda lower, upper: upper
	) == 16.0
	assert exponential_backoff_delay(
		50, 1.0, 300.0, random_source=lambda lower, upper: upper
	) == 300.0

	_, _, _, outbox = _seed_published_event(db_session)
	now = datetime.now(timezone.utc)
	outbox.state = "leased"
	outbox.lease_owner = uuid.uuid4()
	outbox.lease_generation = 1
	outbox.lease_expires_at = now - timedelta(seconds=1)
	outbox.attempt_count = 2
	db_session.flush()
	db_session.commit()

	assert recover_stale_leases(
		db_session,
		now,
		max_attempts=10,
		random_source=lambda lower, upper: upper,
	) == (1, 0)
	db_session.refresh(outbox)
	assert outbox.available_at == now + timedelta(seconds=2)
	assert outbox.attempt_count == 2

	owner = uuid.uuid4()
	assert claim_pending(
		db_session,
		owner,
		now + timedelta(seconds=1.999),
		now + timedelta(seconds=32),
		1,
		outbox.destination,
	) == ()
	claimed = claim_pending(
		db_session,
		owner,
		outbox.available_at,
		outbox.available_at + timedelta(seconds=30),
		1,
		outbox.destination,
	)
	assert len(claimed) == 1
	assert claimed[0].attempt_count == 3


def test_publisher_backs_off_and_quarantines_after_max_attempts(
	db_session: Session,
) -> None:
	_, _, event_key, outbox = _seed_published_event(db_session)
	now = datetime.now(timezone.utc)
	outbox.state = "pending"
	outbox.published_at = None
	outbox.attempt_count = 0
	outbox.lease_generation = 0
	outbox.lease_owner = None
	outbox.lease_expires_at = None
	outbox.available_at = now - timedelta(seconds=1)
	db_session.flush()
	db_session.commit()

	class UnavailableStreams:
		async def publish(self, *args, **kwargs):
			assert not db_session.in_transaction()
			raise RedisUnavailableError("offline")

	asyncio.run(
		publish_claimed_batch(
			db_session,
			UnavailableStreams(),
			uuid.uuid4(),
			now,
			base_backoff_seconds=2,
		)
	)
	db_session.refresh(outbox)
	assert outbox.state == "pending"
	assert outbox.attempt_count == 1
	assert outbox.last_error_code == "redis_unavailable"
	assert outbox.available_at > now

	outbox.attempt_count = 9
	outbox.lease_generation = 9
	outbox.available_at = now - timedelta(seconds=1)
	db_session.flush()
	db_session.commit()
	asyncio.run(
		publish_claimed_batch(
			db_session,
			UnavailableStreams(),
			uuid.uuid4(),
			now,
			base_backoff_seconds=2,
		)
	)
	db_session.refresh(outbox)
	assert outbox.state == "dead"
	assert outbox.last_error_code == "redis_unavailable"
	quarantine = db_session.query(StreamQuarantine).filter(
		StreamQuarantine.event_id == event_key.event_id,
		StreamQuarantine.consumer_group == "calmops-outbox-publisher",
	).one()
	assert quarantine.stream_name == outbox.destination
	assert quarantine.error_code == "redis_unavailable"
	assert db_session.query(OutboxAttempt).filter(
		OutboxAttempt.outbox_event_id == outbox.id,
		OutboxAttempt.lease_generation == 10,
		OutboxAttempt.outcome == "dead",
	).count() == 1


def test_published_event_retries_use_unique_fenced_generations(
	db_session: Session,
) -> None:
	_, _, event_key, outbox = _seed_published_event(db_session)
	now = datetime.now(timezone.utc)
	outbox.lease_generation = 1
	outbox.attempt_count = 2
	outbox.published_at = now
	db_session.flush()

	assert mark_republished(
		db_session,
		outbox.id,
		event_key.event_id,
		1,
		"1700000000004-0",
		now,
		now,
		now + timedelta(seconds=30),
	)
	db_session.refresh(outbox)
	assert outbox.lease_generation == 1
	assert not mark_republished(
		db_session,
		outbox.id,
		event_key.event_id,
		0,
		"1700000000005-0",
		now + timedelta(seconds=1),
		now,
		now + timedelta(seconds=30),
	)
	db_session.refresh(outbox)
	assert outbox.lease_generation == 1
	assert db_session.query(OutboxAttempt).filter(
		OutboxAttempt.outbox_event_id == outbox.id
	).count() == 1


def test_published_event_reconcile_failure_is_recorded_and_propagated(
	db_session: Session,
) -> None:
	_, _, event_key, outbox = _seed_published_event(db_session)
	now = datetime.now(timezone.utc)
	outbox.attempt_count = 1
	outbox.lease_generation = 1
	outbox.published_at = now - timedelta(seconds=40)
	db_session.flush()
	db_session.commit()

	class UnavailableStreams:
		async def publish(self, *args, **kwargs):
			raise RedisUnavailableError("offline")

	try:
		asyncio.run(
			recover_published_events(
				db_session,
				UnavailableStreams(),
				"calmops:telemetry",
				now,
			)
		)
	except RedisUnavailableError:
		pass
	else:
		raise AssertionError("Redis reconciliation failure was not propagated")

	db_session.refresh(outbox)
	assert outbox.state == "published"
	assert outbox.lease_generation == 2
	assert outbox.attempt_count == 2
	assert outbox.last_error_code == "redis_unavailable"
	assert db_session.query(OutboxAttempt).filter(
		OutboxAttempt.outbox_event_id == outbox.id,
		OutboxAttempt.lease_generation == 2,
		OutboxAttempt.outcome == "failed",
	).count() == 1


def test_reconciliation_claims_only_due_rows_within_batch_limit(
	db_session: Session,
) -> None:
	_, _, _, ineligible = _seed_published_event(db_session)
	_, _, _, eligible_first = _seed_published_event(db_session)
	_, _, _, eligible_second = _seed_published_event(db_session)
	now = datetime.now(timezone.utc)
	ineligible.available_at = now + timedelta(seconds=60)
	ineligible.published_at = now - timedelta(days=1)
	ineligible.attempt_count = 1
	eligible_first.available_at = now - timedelta(seconds=2)
	eligible_second.available_at = now - timedelta(seconds=1)
	eligible_first.attempt_count = 1
	eligible_second.attempt_count = 1
	db_session.commit()
	published_ids: list[str] = []

	class RecordingStreams:
		async def publish(self, stream, event):
			published_ids.append(event.event_id)
			return PublishedEvent(event.event_id, f"{len(published_ids)}-0")

	streams = RecordingStreams()
	retry_at_upper_bound = lambda lower, upper: upper

	assert asyncio.run(
		recover_published_events(
			db_session,
			streams,
			"calmops:telemetry",
			now,
			batch_size=1,
			random_source=retry_at_upper_bound,
		)
	) == 1
	assert asyncio.run(
		recover_published_events(
			db_session,
			streams,
			"calmops:telemetry",
			now,
			batch_size=1,
			random_source=retry_at_upper_bound,
		)
	) == 1

	assert published_ids == [
		str(eligible_first.event_id),
		str(eligible_second.event_id),
	]
	db_session.refresh(ineligible)
	db_session.refresh(eligible_first)
	db_session.refresh(eligible_second)
	assert ineligible.attempt_count == 1
	assert eligible_first.attempt_count == 2
	assert eligible_second.attempt_count == 2
	assert ineligible.available_at > now


def test_reconciliation_attempts_remaining_batch_after_redis_failure(
	db_session: Session,
) -> None:
	outboxes = [
		_seed_published_event(db_session)[3]
		for _ in range(3)
	]
	now = datetime.now(timezone.utc)
	for outbox in outboxes:
		outbox.available_at = now - timedelta(seconds=1)
		outbox.attempt_count = 1
	db_session.commit()
	attempted: list[str] = []

	class PartiallyUnavailableStreams:
		async def publish(self, stream, event):
			attempted.append(event.event_id)
			if len(attempted) == 1:
				raise RedisUnavailableError("offline")
			return PublishedEvent(event.event_id, f"{len(attempted)}-0")

	with pytest.raises(RedisUnavailableError):
		asyncio.run(
			recover_published_events(
				db_session,
				PartiallyUnavailableStreams(),
				"calmops:telemetry",
				now,
				batch_size=3,
				random_source=lambda lower, upper: upper,
			)
		)

	assert len(attempted) == 3
	for outbox in outboxes:
		db_session.refresh(outbox)
		assert outbox.attempt_count == 2
		assert outbox.lease_generation == 1
		assert outbox.available_at > now
	assert db_session.query(OutboxAttempt).filter(
		OutboxAttempt.outcome.in_(("failed", "published")),
	).count() == 3


def test_concurrent_reconciliation_cannot_claim_same_due_event(
	db_session: Session,
) -> None:
	_, _, _, outbox = _seed_published_event(db_session)
	now = datetime.now(timezone.utc)
	outbox.available_at = now - timedelta(seconds=1)
	outbox.attempt_count = 1
	db_session.commit()
	engine = db_session.get_bind()
	first_session = Session(engine)
	second_session = Session(engine)

	async def run_concurrently() -> tuple[int, int]:
		started = asyncio.Event()
		release = asyncio.Event()

		class PausingStreams:
			async def publish(self, stream, event):
				started.set()
				await release.wait()
				return PublishedEvent(event.event_id, "1700000000007-0")

		streams = PausingStreams()
		first = asyncio.create_task(
			recover_published_events(
				first_session,
				streams,
				"calmops:telemetry",
				now,
				batch_size=1,
				random_source=lambda lower, upper: upper,
			)
		)
		await asyncio.wait_for(started.wait(), timeout=5)
		second_count = await recover_published_events(
			second_session,
			streams,
			"calmops:telemetry",
			now,
			batch_size=1,
			random_source=lambda lower, upper: upper,
		)
		release.set()
		first_count = await asyncio.wait_for(first, timeout=5)
		return first_count, second_count

	try:
		assert asyncio.run(run_concurrently()) == (1, 0)
	finally:
		first_session.close()
		second_session.close()
	db_session.refresh(outbox)
	assert outbox.attempt_count == 2
	assert outbox.lease_generation == 1


def test_reconciliation_quarantines_missing_authoritative_payload(
	db_session: Session,
) -> None:
	_, _, event_key, outbox = _seed_published_event(db_session)
	db_session.delete(
		db_session.get(
			TelemetryEvent,
			(event_key.event_time, event_key.event_id),
		)
	)
	db_session.commit()

	class UnusedStreams:
		async def publish(self, *args, **kwargs):
			raise AssertionError("Missing authoritative payload must not publish.")

	assert asyncio.run(
		recover_published_events(
			db_session,
			UnusedStreams(),
			"calmops:telemetry",
			datetime.now(timezone.utc),
		)
	) == 0
	db_session.refresh(outbox)
	assert outbox.state == "dead"
	assert outbox.last_error_code == "authoritative_payload_missing"
	assert db_session.query(StreamQuarantine).filter(
		StreamQuarantine.event_id == event_key.event_id,
		StreamQuarantine.error_code == "authoritative_payload_missing",
	).count() == 1


def test_consumer_commits_processing_before_acknowledgement(
	monkeypatch,
) -> None:
	order: list[str] = []
	entry = StreamEntry(
		stream="calmops:telemetry",
		entry_id="1700000000003-0",
		event_id=str(uuid.uuid4()),
		payload={},
	)

	class FakeDatabase:
		def commit(self) -> None:
			order.append("commit")

	class FakeStreams:
		async def create_consumer_group(self, stream: str, group: str) -> None:
			order.append("create_group")

		async def read_group(
			self,
			stream: str,
			group: str,
			consumer: str,
			**kwargs,
		) -> tuple[StreamEntry, ...]:
			order.append("read")
			return (entry,)

		async def acknowledge(
			self,
			stream: str,
			group: str,
			*entry_ids: str,
		) -> int:
			order.append("ack")
			return len(entry_ids)

	def process(*args, **kwargs) -> bool:
		order.append("process")
		return True

	monkeypatch.setattr(
		telemetry_processing,
		"process_stream_entry",
		process,
	)
	result = asyncio.run(
		telemetry_processing.consume_batch(
			FakeDatabase(),
			FakeStreams(),
			"calmops:telemetry",
			"test-consumer",
			"worker-1",
		)
	)

	assert result == (1, 0)
	assert order == ["create_group", "read", "process", "commit", "ack"]


def test_recovered_consumer_preserves_cursor_and_commits_before_ack(
	monkeypatch,
) -> None:
	order: list[str] = []
	entry = StreamEntry(
		stream="calmops:telemetry",
		entry_id="1700000000006-0",
		event_id=str(uuid.uuid4()),
		payload={},
	)

	class FakeDatabase:
		def commit(self) -> None:
			order.append("commit")

	class FakeStreams:
		async def create_consumer_group(self, stream: str, group: str) -> None:
			order.append("create_group")

		async def recover_abandoned(
			self,
			stream: str,
			group: str,
			consumer: str,
			**kwargs,
		):
			order.append("recover")
			return ClaimedBatch(
				next_start_id="1700000000007-0",
				entries=(entry,),
			)

		async def acknowledge(
			self,
			stream: str,
			group: str,
			*entry_ids: str,
		) -> int:
			order.append("ack")
			return len(entry_ids)

	monkeypatch.setattr(
		telemetry_processing,
		"process_stream_entry",
		lambda *args, **kwargs: order.append("process") or True,
	)
	result = asyncio.run(
		telemetry_processing.consume_recovered_batch(
			FakeDatabase(),
			FakeStreams(),
			"calmops:telemetry",
			"test-consumer",
			"worker-1",
		)
	)

	assert result == (1, 0, "1700000000007-0")
	assert order == ["create_group", "recover", "process", "commit", "ack"]
