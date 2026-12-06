"""Persistence checks for a run-unique disposable migration database."""

import asyncio
import os
import re
import threading
import uuid
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, delete, func, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError, ProgrammingError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.models import (
	OutboxAttempt,
	OutboxEvent,
	ProcessingReceipt,
	Service,
	ServiceAPIKey,
	StreamQuarantine,
	TelemetryEvent,
	TelemetryEventKey,
	Tenant,
)
from app.models.tenant import DEFAULT_TENANT_ID
from app.schemas.telemetry import TelemetryBatch
from app.integrations.redis_streams import PublishedEvent
from app.core.config import settings
from app.services import outbox_publisher
from app.services.reconciliation import recover_stale_leases
from app.services import telemetry as telemetry_service
from app.services.telemetry import (
	IngestionBackpressureError,
	ingest,
)
from app.services.telemetry_auth import (
	AuthenticationError,
	authenticate,
	generate_key,
	revoke_service_key,
	verifier,
)


_DATABASE_URL = os.environ.get("CALMOPS_MIGRATION_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
	not _DATABASE_URL,
	reason="requires the dedicated disposable telemetry migration database",
)


@pytest.fixture(scope="module")
def migration_engine():
	if not _DATABASE_URL:
		pytest.skip("migration database URL is not configured")
	database_name = os.environ.get("CALMOPS_MIGRATION_TEST_DATABASE_NAME", "")
	url = make_url(_DATABASE_URL)
	if (
		url.drivername != "postgresql+pg8000"
		or url.host != "127.0.0.1"
		or url.port != 5434
		or url.username != "calmops_migrator"
		or re.fullmatch(r"calmops_test_run_[0-9a-f]{12}", database_name) is None
		or url.database != database_name
	):
		pytest.fail("integration tests require the run-unique migration database")

	engine = create_engine(_DATABASE_URL, pool_pre_ping=True)
	with engine.connect() as connection:
		identity = connection.execute(
			text(
				"SELECT current_database(), current_user, "
				"inet_server_port(), current_setting('server_version_num')"
			)
		).one()
	if identity[0] != database_name or identity[1] != "calmops_migrator":
		engine.dispose()
		pytest.fail("migration test connection identity does not match its URL")
	yield engine
	engine.dispose()


@pytest.fixture(scope="module")
def runtime_engine(migration_engine: object):
	runtime_url = os.environ.get("CALMOPS_MIGRATION_TEST_RUNTIME_DATABASE_URL")
	if not runtime_url:
		pytest.fail("runtime role URL is required for privilege integration tests")
	url = make_url(runtime_url)
	if (
		url.drivername != "postgresql+pg8000"
		or url.host != "127.0.0.1"
		or url.port != 5434
		or url.username != "calmops_app_rw"
		or url.database
		!= os.environ.get("CALMOPS_MIGRATION_TEST_DATABASE_NAME")
	):
		pytest.fail("runtime integration tests require the same disposable database")
	engine = create_engine(runtime_url, pool_pre_ping=True)
	with engine.connect() as connection:
		identity = connection.execute(
			text("SELECT current_database(), current_user")
		).one()
	if identity != (url.database, "calmops_app_rw"):
		engine.dispose()
		pytest.fail("runtime connection identity does not match its URL")
	yield engine
	engine.dispose()


def _create_identity(session: Session) -> tuple[ServiceAPIKey, TelemetryEventKey]:
	service = Service(name=f"migration-test-{uuid.uuid4()}")
	session.add(service)
	session.flush()

	credential = ServiceAPIKey(
		public_key_id=f"test-{uuid.uuid4().hex}",
		service_id=service.id,
		tenant_id=service.tenant_id,
		verifier_hash="test-only-verifier-hash",
	)
	session.add(credential)
	session.flush()

	now = datetime.now(timezone.utc)
	key = TelemetryEventKey(
		event_id=uuid.uuid4(),
		service_id=service.id,
		tenant_id=service.tenant_id,
		credential_id=credential.id,
		idempotency_key=f"test-{uuid.uuid4().hex}",
		payload_digest="a" * 64,
		canonicalization_version="2",
		event_time=now,
		received_at=now,
	)
	session.add(key)
	session.flush()
	return credential, key


def _create_event(
	session: Session,
	credential: ServiceAPIKey,
	key: TelemetryEventKey,
) -> TelemetryEvent:
	event = TelemetryEvent(
		event_time=key.event_time,
		event_id=key.event_id,
		service_id=key.service_id,
		tenant_id=key.tenant_id,
		credential_id=credential.id,
		environment="test",
		received_at=key.received_at,
		kind="metric",
		contract_version="1.0",
		payload={"metric_name": "requests.total", "value": 2**53 + 1},
	)
	session.add(event)
	session.flush()
	return event


def _create_live_credential(engine: object) -> tuple[uuid.UUID, str, str]:
	public_id, verifier_hash, token = generate_key()
	secret = token.rsplit(".", maxsplit=1)[1]
	with Session(engine) as session:
		service = Service(
			name=f"revocation-test-{uuid.uuid4()}",
			environment="test",
			is_active=True,
		)
		session.add(service)
		session.flush()
		credential = ServiceAPIKey(
			public_key_id=public_id,
			service_id=service.id,
			tenant_id=service.tenant_id,
			verifier_hash=verifier_hash,
		)
		session.add(credential)
		session.commit()
		return service.id, public_id, token


def _delete_service_records(engine: object, service_id: uuid.UUID) -> None:
	with Session(engine) as session:
		event_ids = select(TelemetryEventKey.event_id).where(
			TelemetryEventKey.service_id == service_id
		)
		outbox_ids = select(OutboxEvent.id).where(
			OutboxEvent.event_id.in_(event_ids)
		)
		session.execute(
			delete(OutboxAttempt).where(
				OutboxAttempt.outbox_event_id.in_(outbox_ids)
			)
		)
		session.execute(
			delete(ProcessingReceipt).where(
				ProcessingReceipt.event_id.in_(event_ids)
			)
		)
		session.execute(
			delete(StreamQuarantine).where(
				StreamQuarantine.event_id.in_(event_ids)
			)
		)
		session.execute(
			delete(OutboxEvent).where(OutboxEvent.id.in_(outbox_ids))
		)
		session.execute(
			delete(TelemetryEvent).where(
				TelemetryEvent.event_id.in_(event_ids)
			)
		)
		session.execute(
			delete(TelemetryEventKey).where(
				TelemetryEventKey.event_id.in_(event_ids)
			)
		)
		session.execute(
			delete(ServiceAPIKey).where(
				ServiceAPIKey.service_id == service_id
			)
		)
		session.execute(delete(Service).where(Service.id == service_id))
		session.commit()


def test_default_tenant_backfill_preserves_legacy_service_and_related_rows(
	migration_engine: object,
) -> None:
	with Session(migration_engine) as session:
		service = session.execute(
			select(Service).where(Service.name == "migration-backfill-sentinel")
		).scalar_one()
		assert service.tenant_id == DEFAULT_TENANT_ID
		assert session.get(Tenant, DEFAULT_TENANT_ID) is not None
		assert session.execute(
			text(
				"SELECT count(*) FROM incidents WHERE service_id = :service_id"
			),
			{"service_id": service.id},
		).scalar_one() == 1
		assert session.execute(
			text(
				"SELECT count(*) FROM evidence "
				"WHERE incident_id IN "
				"(SELECT id FROM incidents WHERE service_id = :service_id)"
			),
			{"service_id": service.id},
		).scalar_one() == 1


def test_new_service_uses_default_tenant_and_event_payload_round_trips(
	migration_engine: object,
) -> None:
	with Session(migration_engine) as session, session.begin():
		credential, key = _create_identity(session)
		event = _create_event(session, credential, key)
		event_time = key.event_time
		event_id = key.event_id
		service_id = key.service_id
		assert event.payload["value"] == 2**53 + 1

	with Session(migration_engine) as session:
		persisted = session.get(
			TelemetryEvent,
			(event_time, event_id),
		)
		assert persisted is not None
		assert persisted.payload["value"] == 2**53 + 1
		assert session.get(Service, service_id).tenant_id == DEFAULT_TENANT_ID


def test_event_key_rejects_mismatched_tenant_and_credential_owner(
	migration_engine: object,
) -> None:
	with Session(migration_engine) as session, session.begin():
		first_credential, first_key = _create_identity(session)
		other_service = Service(name=f"other-{uuid.uuid4()}")
		session.add(other_service)
		session.flush()
		invalid_key = TelemetryEventKey(
			event_id=uuid.uuid4(),
			service_id=other_service.id,
			tenant_id=other_service.tenant_id,
			credential_id=first_credential.id,
			idempotency_key=f"cross-service-{uuid.uuid4().hex}",
			payload_digest="b" * 64,
			canonicalization_version="2",
			event_time=first_key.event_time + timedelta(seconds=1),
			received_at=first_key.received_at + timedelta(seconds=1),
		)
		session.add(invalid_key)
		with pytest.raises((IntegrityError, ProgrammingError)):
			session.flush()
		session.rollback()


def test_event_ledger_rejects_reused_service_idempotency_key(
	migration_engine: object,
) -> None:
	with Session(migration_engine) as session:
		credential, key = _create_identity(session)
		session.commit()
		duplicate = TelemetryEventKey(
			event_id=uuid.uuid4(),
			service_id=key.service_id,
			tenant_id=key.tenant_id,
			credential_id=credential.id,
			idempotency_key=key.idempotency_key,
			payload_digest="c" * 64,
			canonicalization_version="2",
			event_time=key.event_time + timedelta(seconds=1),
			received_at=key.received_at + timedelta(seconds=1),
		)
		session.add(duplicate)
		with pytest.raises((IntegrityError, ProgrammingError)):
			session.flush()
		session.rollback()


def test_outbox_constraints_and_processed_state_are_monotonic(
	migration_engine: object,
) -> None:
	with Session(migration_engine) as session:
		credential, key = _create_identity(session)
		event_id = key.event_id
		_create_event(session, credential, key)
		processed_at = datetime.now(timezone.utc)
		outbox = OutboxEvent(
			event_id=event_id,
			destination="telemetry",
			event_type="telemetry.accepted",
			schema_version="1",
			state="processed",
			processed_at=processed_at,
		)
		session.add(outbox)
		session.commit()

		with pytest.raises(
			(IntegrityError, ProgrammingError),
			match="processed outbox rows",
		):
			session.execute(
				update(OutboxEvent)
				.where(OutboxEvent.id == outbox.id)
				.values(
					state="published",
					published_at=datetime.now(timezone.utc),
				)
			)
		session.rollback()

	with Session(migration_engine) as session:
		invalid_lease = OutboxEvent(
			event_id=event_id,
			destination=f"invalid-{uuid.uuid4()}",
			event_type="telemetry.accepted",
			schema_version="1",
			state="leased",
		)
		session.add(invalid_lease)
		with pytest.raises((IntegrityError, ProgrammingError)):
			session.flush()
		session.rollback()


def test_receipts_attempts_and_quarantine_enforce_durable_identity(
	migration_engine: object,
) -> None:
	with Session(migration_engine) as session:
		credential, key = _create_identity(session)
		_create_event(session, credential, key)
		outbox = OutboxEvent(
			event_id=key.event_id,
			destination="telemetry",
			event_type="telemetry.accepted",
			schema_version="1",
		)
		session.add(outbox)
		session.flush()
		now = datetime.now(timezone.utc)
		session.add_all(
			[
				OutboxAttempt(
					outbox_event_id=outbox.id,
					lease_generation=1,
					started_at=now - timedelta(seconds=1),
					completed_at=now,
					outcome="published",
				),
				ProcessingReceipt(
					event_id=key.event_id,
					processor_name="telemetry",
					processor_version="1",
					stream_entry_id="1-0",
				),
				StreamQuarantine(
					stream_name="telemetry",
					consumer_group="processor",
					stream_entry_id=f"quarantine-{uuid.uuid4().hex}",
					event_id=key.event_id,
					payload_digest="d" * 64,
					error_code="invalid_envelope",
				),
			]
		)
		session.commit()

		duplicate_receipt = ProcessingReceipt(
			event_id=key.event_id,
			processor_name="telemetry",
			processor_version="1",
			stream_entry_id="3-0",
		)
		session.add(duplicate_receipt)
		with pytest.raises((IntegrityError, ProgrammingError)):
			session.flush()
		session.rollback()


def test_runtime_and_mcp_privileges_exclude_credential_writes_and_payload_reads(
	migration_engine: object,
	runtime_engine: object,
) -> None:
	with Session(migration_engine) as session:
		privileges = session.execute(
			text(
				"SELECT "
				"has_table_privilege('calmops_app_rw', 'public.tenants', 'SELECT'), "
				"has_table_privilege('calmops_app_rw', 'public.service_api_keys', 'SELECT'), "
				"has_table_privilege('calmops_app_rw', 'public.service_api_keys', 'INSERT'), "
				"has_table_privilege('calmops_app_rw', 'public.service_api_keys', 'UPDATE'), "
				"has_table_privilege('calmops_app_rw', 'public.service_api_keys', 'DELETE'), "
				"has_table_privilege('calmops_app_rw', 'public.telemetry_events', 'INSERT'), "
				"has_table_privilege('calmops_mcp_ro', 'public.tenants', 'SELECT'), "
				"has_table_privilege('calmops_mcp_ro', 'public.service_api_keys', 'SELECT'), "
				"has_column_privilege('calmops_mcp_ro', 'public.service_api_keys', "
				"'verifier_hash', 'SELECT'), "
				"has_table_privilege('calmops_mcp_ro', 'public.telemetry_events', 'SELECT')"
			)
		).one()
		assert privileges == (
			True, True, False, False, False, True, True, False, False, False
		)

	with runtime_engine.connect() as connection:
		assert connection.execute(
			text(
				"SELECT has_schema_privilege(current_user, 'public', 'CREATE'), "
				"has_table_privilege(current_user, 'public.service_api_keys', 'UPDATE'), "
				"has_table_privilege(current_user, 'public.telemetry_events', 'DELETE')"
			)
		).one() == (False, False, False)
		with pytest.raises(ProgrammingError, match="permission denied"):
			connection.execute(text("DELETE FROM public.telemetry_event_keys"))
		connection.rollback()
		with pytest.raises(ProgrammingError, match="permission denied"):
			connection.execute(
				text("TRUNCATE TABLE public.telemetry_event_keys")
			)
		connection.rollback()


def test_runtime_role_can_authenticate_with_read_only_credential_access(
	migration_engine: object,
	runtime_engine: object,
) -> None:
	secret = uuid.uuid4().hex * 2
	public_key_id = uuid.uuid4().hex
	now = datetime.now(timezone.utc)
	with Session(migration_engine) as session:
		service = Service(
			name=f"runtime-auth-{uuid.uuid4()}",
			environment="test",
			is_active=True,
		)
		session.add(service)
		session.flush()
		credential = ServiceAPIKey(
			public_key_id=public_key_id,
			service_id=service.id,
			tenant_id=service.tenant_id,
			verifier_hash=verifier(secret),
		)
		session.add(credential)
		session.commit()
		service_id = service.id
		tenant_id = service.tenant_id

	with Session(runtime_engine) as session:
		principal = authenticate(
			session,
			f"Bearer co1.{public_key_id}.{secret}",
			now,
		)

	assert principal.service_id == service_id
	assert principal.tenant_id == tenant_id


def test_ingestion_lock_serializes_revocation_until_ingest_commits(
	migration_engine: object,
	runtime_engine: object,
	monkeypatch: pytest.MonkeyPatch,
) -> None:
	service_id, _, token = _create_live_credential(migration_engine)
	authorization = f"Bearer {token}"
	batch = TelemetryBatch.model_validate(
		{
			"contract_version": "1.0",
			"events": [
				{
					"kind": "log",
					"idempotency_key": f"revoke-race-{uuid.uuid4().hex}",
					"event_time": datetime.now(timezone.utc).isoformat(),
					"body": "ingestion ordered before revocation",
				}
			],
		}
	)
	persist_entered = threading.Event()
	allow_ingest_commit = threading.Event()
	revoke_started = threading.Event()
	auth_transaction: dict[str, int] = {}
	original_authenticate = telemetry_service.authenticate
	original_persist = telemetry_service.persist

	def observe_authentication(db, authorization, now):
		principal = original_authenticate(db, authorization, now)
		assert db.scalar(text("SHOW transaction_isolation")) == "read committed"
		auth_transaction["backend_pid"] = db.scalar(
			text("SELECT pg_backend_pid()")
		)
		auth_transaction["transaction_id"] = db.scalar(
			text("SELECT txid_current()")
		)
		return principal

	def pause_after_persist(*args, **kwargs):
		db = args[0]
		assert db.in_transaction()
		assert db.scalar(text("SHOW transaction_isolation")) == "read committed"
		assert db.scalar(text("SELECT pg_backend_pid()")) == auth_transaction[
			"backend_pid"
		]
		assert db.scalar(text("SELECT txid_current()")) == auth_transaction[
			"transaction_id"
		]
		result = original_persist(*args, **kwargs)
		persist_entered.set()
		if not allow_ingest_commit.wait(timeout=10):
			raise TimeoutError("test did not release ingestion transaction")
		return result

	monkeypatch.setattr(
		telemetry_service,
		"authenticate",
		observe_authentication,
	)
	monkeypatch.setattr(telemetry_service, "persist", pause_after_persist)

	def ingest_worker():
		with Session(runtime_engine) as session:
			return ingest(session, authorization, batch)

	def revoke_worker():
		revoke_started.set()
		with Session(migration_engine) as session:
			with session.begin():
				return revoke_service_key(
					session,
					service_id,
					token.split(".")[1],
				)

	try:
		with ThreadPoolExecutor(max_workers=2) as executor:
			ingest_future = executor.submit(ingest_worker)
			assert persist_entered.wait(timeout=5)
			revoke_future = executor.submit(revoke_worker)
			assert revoke_started.wait(timeout=5)
			with pytest.raises(TimeoutError):
				revoke_future.result(timeout=0.25)
			allow_ingest_commit.set()
			result = ingest_future.result(timeout=10)
			assert result.accepted_count == 1
			assert revoke_future.result(timeout=10) is True

		with Session(runtime_engine) as session:
			with pytest.raises(AuthenticationError):
				authenticate(session, authorization, datetime.now(timezone.utc))
		with Session(migration_engine) as session:
			assert session.scalar(
				select(func.count(TelemetryEventKey.event_id)).where(
					TelemetryEventKey.service_id == service_id
				)
			) == 1
	finally:
		allow_ingest_commit.set()
		_delete_service_records(migration_engine, service_id)


def test_authentication_waits_for_committed_revocation(
	migration_engine: object,
	runtime_engine: object,
) -> None:
	service_id, _, token = _create_live_credential(migration_engine)
	authorization = f"Bearer {token}"
	revocation_started = threading.Event()
	allow_revocation_commit = threading.Event()
	auth_started = threading.Event()

	def revoke_worker():
		with Session(migration_engine) as session:
			with session.begin():
				assert revoke_service_key(
					session,
					service_id,
					token.split(".")[1],
				)
				revocation_started.set()
				if not allow_revocation_commit.wait(timeout=10):
					raise TimeoutError("test did not release revocation transaction")

	def authenticate_worker():
		auth_started.set()
		with Session(runtime_engine) as session:
			return authenticate(
				session,
				authorization,
				datetime.now(timezone.utc),
			)

	try:
		with ThreadPoolExecutor(max_workers=2) as executor:
			revoke_future = executor.submit(revoke_worker)
			assert revocation_started.wait(timeout=5)
			auth_future = executor.submit(authenticate_worker)
			assert auth_started.wait(timeout=5)
			with pytest.raises(TimeoutError):
				auth_future.result(timeout=0.25)
			allow_revocation_commit.set()
			revoke_future.result(timeout=10)
			with pytest.raises(AuthenticationError):
				auth_future.result(timeout=10)
	finally:
		allow_revocation_commit.set()
		_delete_service_records(migration_engine, service_id)


def test_concurrent_runtime_ingest_is_idempotent(
	migration_engine: object,
	runtime_engine: object,
) -> None:
	public_id, verifier_hash, bearer_token = generate_key()
	now = datetime.now(timezone.utc)
	with Session(migration_engine) as session:
		service = Service(
			name=f"concurrent-ingest-{uuid.uuid4()}",
			environment="test",
			is_active=True,
		)
		session.add(service)
		session.flush()
		credential = ServiceAPIKey(
			public_key_id=public_id,
			service_id=service.id,
			tenant_id=service.tenant_id,
			verifier_hash=verifier_hash,
		)
		session.add(credential)
		session.commit()
		service_id = service.id

	batch = TelemetryBatch.model_validate(
		{
			"contract_version": "1.0",
			"events": [
				{
					"kind": "log",
					"idempotency_key": f"concurrent-{uuid.uuid4().hex}",
					"event_time": now.isoformat(),
					"body": "same request",
				}
			],
		}
	)
	authorization = f"Bearer {bearer_token}"
	barrier = threading.Barrier(2)

	def submit() -> str:
		with Session(runtime_engine) as session:
			barrier.wait(timeout=10)
			return ingest(
				session,
				authorization,
				batch,
			).results[0].disposition

	try:
		with ThreadPoolExecutor(max_workers=2) as executor:
			dispositions = tuple(executor.map(lambda _: submit(), range(2)))
		assert sorted(dispositions) == ["accepted", "duplicate"]
		with Session(migration_engine) as session:
			event_ids = tuple(
				session.scalars(
					select(TelemetryEventKey.event_id).where(
						TelemetryEventKey.service_id == service_id,
						TelemetryEventKey.idempotency_key
						== batch.events[0].idempotency_key,
					)
				)
			)
			assert len(event_ids) == 1
			assert session.scalar(
				select(func.count(OutboxEvent.id)).where(
					OutboxEvent.event_id == event_ids[0]
				)
			) == 1
			assert session.scalar(
				select(func.count(TelemetryEvent.event_id)).where(
					TelemetryEvent.event_id == event_ids[0]
				)
			) == 1
	finally:
		with Session(migration_engine) as session:
			event_ids = select(TelemetryEventKey.event_id).where(
				TelemetryEventKey.service_id == service_id
			)
			outbox_ids = select(OutboxEvent.id).where(
				OutboxEvent.event_id.in_(event_ids)
			)
			session.execute(
				delete(OutboxAttempt).where(
					OutboxAttempt.outbox_event_id.in_(outbox_ids)
				)
			)
			session.execute(
				delete(ProcessingReceipt).where(
					ProcessingReceipt.event_id.in_(event_ids)
				)
			)
			session.execute(
				delete(StreamQuarantine).where(
					StreamQuarantine.event_id.in_(event_ids)
				)
			)
			session.execute(
				delete(OutboxEvent).where(OutboxEvent.event_id.in_(event_ids))
			)
			session.execute(
				delete(TelemetryEvent).where(
					TelemetryEvent.event_id.in_(event_ids)
				)
			)
			session.execute(
				delete(TelemetryEventKey).where(
					TelemetryEventKey.event_id.in_(event_ids)
				)
			)
			session.execute(
				delete(ServiceAPIKey).where(
					ServiceAPIKey.service_id == service_id
				)
			)
			session.execute(delete(Service).where(Service.id == service_id))
			session.commit()


def test_concurrent_distinct_ingest_observes_strict_backpressure(
	migration_engine: object,
	runtime_engine: object,
	monkeypatch,
) -> None:
	public_id, verifier_hash, bearer_token = generate_key()
	with Session(migration_engine) as session:
		service = Service(
			name=f"concurrent-capacity-{uuid.uuid4()}",
			environment="test",
			is_active=True,
		)
		session.add(service)
		session.flush()
		session.add(
			ServiceAPIKey(
				public_key_id=public_id,
				service_id=service.id,
				tenant_id=service.tenant_id,
				verifier_hash=verifier_hash,
			)
		)
		session.commit()
		service_id = service.id
	monkeypatch.setattr(settings, "TELEMETRY_PENDING_OUTBOX_LIMIT", 1)

	now = datetime.now(timezone.utc)
	batches = tuple(
		TelemetryBatch.model_validate(
			{
				"contract_version": "1.0",
				"events": [
					{
						"kind": "log",
						"idempotency_key": f"strict-capacity-{uuid.uuid4().hex}",
						"event_time": now.isoformat(),
						"body": "concurrent admission",
					}
				],
			}
		)
		for _ in range(2)
	)
	barrier = threading.Barrier(2)

	def submit(batch: TelemetryBatch) -> str:
		with Session(runtime_engine) as session:
			barrier.wait(timeout=10)
			try:
				return ingest(
					session,
					f"Bearer {bearer_token}",
					batch,
				).results[0].disposition
			except IngestionBackpressureError:
				return "backpressured"

	try:
		with ThreadPoolExecutor(max_workers=2) as executor:
			results = tuple(executor.map(submit, batches))
		assert sorted(results) == ["accepted", "backpressured"]
		with Session(migration_engine) as session:
			assert session.scalar(
				select(func.count(OutboxEvent.id)).where(
					OutboxEvent.destination == "calmops:telemetry",
					OutboxEvent.state.in_(("pending", "leased", "published")),
					OutboxEvent.event_id.in_(
						select(TelemetryEventKey.event_id).where(
							TelemetryEventKey.service_id == service_id
						)
					),
				)
			) == 1
	finally:
		with Session(migration_engine) as session:
			event_ids = select(TelemetryEventKey.event_id).where(
				TelemetryEventKey.service_id == service_id
			)
			outbox_ids = select(OutboxEvent.id).where(
				OutboxEvent.event_id.in_(event_ids)
			)
			session.execute(
				delete(OutboxAttempt).where(
					OutboxAttempt.outbox_event_id.in_(outbox_ids)
				)
			)
			session.execute(
				delete(OutboxEvent).where(OutboxEvent.event_id.in_(event_ids))
			)
			session.execute(
				delete(TelemetryEvent).where(
					TelemetryEvent.event_id.in_(event_ids)
				)
			)
			session.execute(
				delete(TelemetryEventKey).where(
					TelemetryEventKey.event_id.in_(event_ids)
				)
			)
			session.execute(
				delete(ServiceAPIKey).where(
					ServiceAPIKey.service_id == service_id
				)
			)
			session.execute(delete(Service).where(Service.id == service_id))
			session.commit()


def test_publisher_commits_lease_before_redis_and_recovers_outcome_crash(
	migration_engine: object,
	runtime_engine: object,
	monkeypatch,
) -> None:
	now = datetime.now(timezone.utc)
	with Session(migration_engine) as session:
		credential, key = _create_identity(session)
		_create_event(session, credential, key)
		outbox = OutboxEvent(
			event_id=key.event_id,
			destination="calmops:telemetry",
			event_type="telemetry.accepted",
			schema_version="1.0",
			available_at=now - timedelta(seconds=1),
		)
		session.add(outbox)
		session.commit()
		service_id = credential.service_id
		event_id = key.event_id
		outbox_id = outbox.id

	publications: list[str] = []

	class RecordingStreams:
		async def publish(self, destination, event):
			assert destination == "calmops:telemetry"
			assert not publisher_db.in_transaction()
			with Session(migration_engine) as verifier_session:
				state = verifier_session.scalar(
					select(OutboxEvent.state).where(
						OutboxEvent.id == outbox_id
					)
				)
			assert state == "leased"
			publications.append(event.event_id)
			return PublishedEvent(
				event_id=event.event_id,
				entry_id=f"1700000000100-{len(publications)}",
			)

	publisher_db = Session(runtime_engine)
	try:
		original_mark = outbox_publisher.mark_published

		def fail_before_outcome(*args, **kwargs):
			raise RuntimeError("simulated process failure before outcome update")

		with monkeypatch.context() as scoped:
			scoped.setattr(
				outbox_publisher,
				"mark_published",
				fail_before_outcome,
			)
			with pytest.raises(RuntimeError, match="simulated process failure"):
				asyncio.run(
					outbox_publisher.publish_claimed_batch(
						publisher_db,
						RecordingStreams(),
						uuid.uuid4(),
						now,
						batch_size=1,
					)
				)
		assert outbox_publisher.mark_published is original_mark
		assert publications == [str(event_id)]
		assert not publisher_db.in_transaction()
		with Session(migration_engine) as session:
			assert session.scalar(
				select(OutboxEvent.state).where(OutboxEvent.id == outbox_id)
			) == "leased"

		assert recover_stale_leases(
			publisher_db,
			now + timedelta(seconds=31),
			max_attempts=10,
		) == (1, 0)
		assert not publisher_db.in_transaction()
		claimed = asyncio.run(
			outbox_publisher.publish_claimed_batch(
				publisher_db,
				RecordingStreams(),
				uuid.uuid4(),
				now + timedelta(seconds=32),
				batch_size=1,
			)
		)
		assert len(claimed) == 1
		assert publications == [str(event_id), str(event_id)]
		with Session(migration_engine) as session:
			assert session.scalar(
				select(OutboxEvent.state).where(OutboxEvent.id == outbox_id)
			) == "published"
	finally:
		publisher_db.close()
		with Session(migration_engine) as session:
			event_ids = select(TelemetryEventKey.event_id).where(
				TelemetryEventKey.service_id == service_id
			)
			outbox_ids = select(OutboxEvent.id).where(
				OutboxEvent.event_id.in_(event_ids)
			)
			session.execute(
				delete(OutboxAttempt).where(
					OutboxAttempt.outbox_event_id.in_(outbox_ids)
				)
			)
			session.execute(
				delete(ProcessingReceipt).where(
					ProcessingReceipt.event_id.in_(event_ids)
				)
			)
			session.execute(
				delete(StreamQuarantine).where(
					StreamQuarantine.event_id.in_(event_ids)
				)
			)
			session.execute(
				delete(OutboxEvent).where(OutboxEvent.event_id.in_(event_ids))
			)
			session.execute(
				delete(TelemetryEvent).where(
					TelemetryEvent.event_id.in_(event_ids)
				)
			)
			session.execute(
				delete(TelemetryEventKey).where(
					TelemetryEventKey.event_id.in_(event_ids)
				)
			)
			session.execute(
				delete(ServiceAPIKey).where(
					ServiceAPIKey.service_id == service_id
				)
			)
			session.execute(delete(Service).where(Service.id == service_id))
			session.commit()


def test_concurrent_stale_lease_recovery_is_fenced_and_delayed(
	migration_engine: object,
) -> None:
	now = datetime.now(timezone.utc)
	with Session(migration_engine) as session:
		credential, key = _create_identity(session)
		outbox = OutboxEvent(
			event_id=key.event_id,
			destination="calmops:telemetry",
			event_type="telemetry.accepted",
			schema_version="1.0",
			state="leased",
			lease_owner=uuid.uuid4(),
			lease_generation=1,
			lease_expires_at=now - timedelta(seconds=1),
			attempt_count=1,
		)
		session.add(outbox)
		session.commit()
		service_id = credential.service_id
		outbox_id = outbox.id

	start = threading.Barrier(2)

	def recover_once() -> tuple[int, int]:
		with Session(migration_engine) as session:
			start.wait(timeout=5)
			return recover_stale_leases(
				session,
				now,
				max_attempts=10,
				random_source=lambda lower, upper: upper,
			)

	try:
		with ThreadPoolExecutor(max_workers=2) as executor:
			results = tuple(
				future.result(timeout=10)
				for future in (
					executor.submit(recover_once),
					executor.submit(recover_once),
				)
			)
		assert sum(recovered for recovered, _ in results) == 1
		assert sum(quarantined for _, quarantined in results) == 0
		with Session(migration_engine) as session:
			recovered = session.get(OutboxEvent, outbox_id)
			assert recovered is not None
			assert recovered.state == "pending"
			assert recovered.attempt_count == 1
			assert recovered.available_at == now + timedelta(seconds=1)
			assert session.scalar(
				select(func.count(OutboxAttempt.id)).where(
					OutboxAttempt.outbox_event_id == outbox_id,
					OutboxAttempt.lease_generation == 1,
					OutboxAttempt.outcome == "lease_expired",
				)
			) == 1
	finally:
		_delete_service_records(migration_engine, service_id)
def test_hypertable_is_partitioned_and_database_has_no_payload_retention_policy(
	migration_engine: object,
) -> None:
	with migration_engine.connect() as connection:
		hypertable = connection.execute(
			text(
				"SELECT "
				"dimensions.dimension_type, "
				"dimensions.time_interval "
				"FROM timescaledb_information.dimensions AS dimensions "
				"JOIN timescaledb_information.hypertables AS hypertables "
				"ON hypertables.hypertable_schema = dimensions.hypertable_schema "
				"AND hypertables.hypertable_name = dimensions.hypertable_name "
				"WHERE dimensions.hypertable_schema = 'public' "
				"AND dimensions.hypertable_name = 'telemetry_events' "
				"AND dimensions.column_name = 'event_time'"
			)
		).one()
		assert hypertable[0].lower() == "time"
		assert hypertable[1] == timedelta(days=1)
		assert connection.execute(
			text(
				"SELECT count(*) FROM timescaledb_information.jobs "
				"WHERE hypertable_name = 'telemetry_events'"
			)
		).scalar_one() == 0


@pytest.fixture(scope="module")
def readiness_admin_engine():
	raw_url = os.environ.get("CALMOPS_MIGRATION_TEST_ADMIN_DATABASE_URL")
	if not raw_url:
		pytest.fail("readiness admin database URL is required")
	expected_database = os.environ.get(
		"CALMOPS_MIGRATION_TEST_DATABASE_NAME",
		"",
	)
	if re.fullmatch(r"calmops_test_run_[0-9a-f]{12}", expected_database) is None:
		pytest.fail("readiness tests require a run-owned disposable database name")
	url = make_url(raw_url)
	if (
		url.drivername != "postgresql+pg8000"
		or url.host != "127.0.0.1"
		or url.port != 5434
		or url.username != "calmops_glibc_admin"
		or url.database != expected_database
	):
		pytest.fail("readiness tests require the candidate administrator role")
	engine = create_engine(raw_url, pool_pre_ping=True)
	with engine.connect() as connection:
		identity = connection.execute(
			text(
				"SELECT current_database(), current_user, "
				"(SELECT system_identifier::text FROM pg_control_system())"
			)
		).one()
	if (
		identity[0] != expected_database
		or identity[1] != "calmops_glibc_admin"
		or identity[2] != "7712579221430718502"
	):
		engine.dispose()
		pytest.fail("readiness test connection identity or cluster mismatch")
	yield engine
	engine.dispose()


def _readiness_sql(stage: str) -> str:
	repo_root = Path(__file__).resolve().parents[2]
	filename = (
		"verify-readiness.sql"
		if stage == "Base"
		else "verify-readiness-telemetry.sql"
	)
	sql = (repo_root / "infrastructure" / "timescaledb" / filename).read_text(
		encoding="utf-8"
	)
	if stage == "Base":
		sql = "\n".join(
			line for line in sql.splitlines()
			if not line.startswith("\\")
		)
	else:
		run_database = os.environ.get(
			"CALMOPS_MIGRATION_TEST_DATABASE_NAME",
			"",
		)
		run_revision = os.environ.get(
			"CALMOPS_MIGRATION_TEST_TELEMETRY_REVISION",
		)
		if run_revision is not None:
			if (
				re.fullmatch(r"calmops_test_run_[0-9a-f]{12}", run_database)
				is None
				or re.fullmatch(r"[0-9a-f]{12}", run_revision) is None
			):
				pytest.fail(
					"Readiness revision override requires a run-owned disposable target."
				)
			permanent_revision = "'3c8d9f4e6a10'"
			if sql.count(permanent_revision) != 2:
				pytest.fail(
					"Telemetry readiness SQL no longer matches the permanent revision contract."
				)
			sql = sql.replace(permanent_revision, f"'{run_revision}'")
	return sql


def _execute_readiness(engine: object, stage: str) -> None:
	with engine.connect() as connection:
		connection.exec_driver_sql(_readiness_sql(stage))


def _postgres_error(error: BaseException) -> tuple[str | None, str]:
	orig = getattr(error, "orig", None)
	details = getattr(orig, "args", ())
	if details and isinstance(details[0], dict):
		message = details[0].get("M") or str(error)
		sqlstate = details[0].get("C")
		return sqlstate, message
	return getattr(error, "sqlstate", None), str(error)


def _assert_readiness_failure(
	engine: object,
	stage: str,
	expected_reason: str,
	sqlstate: str = "P0001",
) -> None:
	with engine.connect() as connection:
		transaction = connection.begin()
		try:
			connection.exec_driver_sql(_readiness_sql(stage))
		except SQLAlchemyError as error:
			actual_sqlstate, message = _postgres_error(error)
			assert actual_sqlstate == sqlstate, (actual_sqlstate, message)
			assert expected_reason in message, message
		else:
			transaction.rollback()
			pytest.fail("readiness unexpectedly passed")
		finally:
			transaction.rollback()


def test_telemetry_readiness_contract_passes_and_performs_no_writes(
	readiness_admin_engine: object,
) -> None:
	engine = readiness_admin_engine
	with engine.connect() as connection:
		before = connection.execute(
			text(
				"SELECT "
				"(SELECT count(*) FROM public.services), "
				"(SELECT count(*) FROM public.telemetry_events), "
				"(SELECT count(*) FROM public.outbox_events)"
			)
		).one()
	_execute_readiness(engine, "Telemetry")
	with engine.connect() as connection:
		after = connection.execute(
			text(
				"SELECT "
				"(SELECT count(*) FROM public.services), "
				"(SELECT count(*) FROM public.telemetry_events), "
				"(SELECT count(*) FROM public.outbox_events)"
			)
		).one()
	assert before == after


def test_base_contract_rejects_telemetry_revision(
	readiness_admin_engine: object,
) -> None:
	with pytest.raises(ProgrammingError) as error:
		_execute_readiness(readiness_admin_engine, "Base")
	_, message = _postgres_error(error.value)
	assert "Unexpected Alembic revision" in message
	_execute_readiness(readiness_admin_engine, "Telemetry")


def test_telemetry_contract_rejects_base_revision(
	readiness_admin_engine: object,
) -> None:
	engine = readiness_admin_engine
	with engine.connect() as connection:
		transaction = connection.begin()
		connection.execute(
			text(
				"UPDATE public.alembic_version "
				"SET version_num = '59ebb7a59cce'"
			)
		)
		with pytest.raises(ProgrammingError) as error:
			connection.exec_driver_sql(_readiness_sql("Telemetry"))
		_, message = _postgres_error(error.value)
		assert "Unexpected Alembic revision" in message
		transaction.rollback()
	_execute_readiness(engine, "Telemetry")


def test_telemetry_contract_rejects_missing_schema_object(
	readiness_admin_engine: object,
) -> None:
	engine = readiness_admin_engine
	with engine.connect() as connection:
		transaction = connection.begin()
		connection.execute(text("DROP TABLE public.stream_quarantine"))
		with pytest.raises(ProgrammingError) as error:
			connection.exec_driver_sql(_readiness_sql("Telemetry"))
		_, message = _postgres_error(error.value)
		assert "Required schema object" in message
		transaction.rollback()
	_execute_readiness(engine, "Telemetry")


def test_telemetry_contract_rejects_unauthorized_mcp_payload_privilege(
	readiness_admin_engine: object,
) -> None:
	engine = readiness_admin_engine
	with engine.connect() as connection:
		transaction = connection.begin()
		connection.execute(
			text(
				"GRANT SELECT ON public.telemetry_events "
				"TO calmops_mcp_ro"
			)
		)
		with pytest.raises(ProgrammingError) as error:
			connection.exec_driver_sql(_readiness_sql("Telemetry"))
		_, message = _postgres_error(error.value)
		assert "MCP role can read credential verifiers or telemetry payloads" in message
		transaction.rollback()
	_execute_readiness(engine, "Telemetry")


def test_telemetry_contract_rejects_incorrect_chunk_interval(
	readiness_admin_engine: object,
) -> None:
	engine = readiness_admin_engine
	with engine.connect() as connection:
		transaction = connection.begin()
		connection.execute(
			text(
				"SELECT set_chunk_time_interval("
				"'public.telemetry_events', INTERVAL '2 days'"
				")"
			)
		)
		with pytest.raises(ProgrammingError) as error:
			connection.exec_driver_sql(_readiness_sql("Telemetry"))
		_, message = _postgres_error(error.value)
		assert "chunk interval" in message
		transaction.rollback()
	_execute_readiness(engine, "Telemetry")


def test_telemetry_contract_rejects_constraint_definition_drift(
	readiness_admin_engine: object,
) -> None:
	engine = readiness_admin_engine
	with engine.connect() as connection:
		transaction = connection.begin()
		connection.execute(
			text(
				"ALTER TABLE public.outbox_events "
				"DROP CONSTRAINT ck_outbox_processed_timestamp"
			)
		)
		connection.execute(
			text(
				"ALTER TABLE public.outbox_events "
				"ADD CONSTRAINT ck_outbox_processed_timestamp "
				"CHECK (processed_at IS NULL) NOT VALID"
			)
		)
		with pytest.raises(ProgrammingError) as error:
			connection.exec_driver_sql(_readiness_sql("Telemetry"))
		_, message = _postgres_error(error.value)
		assert "ck_outbox_processed_timestamp" in message
		transaction.rollback()
	_execute_readiness(engine, "Telemetry")


def test_telemetry_contract_rejects_disabled_processed_trigger(
	readiness_admin_engine: object,
) -> None:
	engine = readiness_admin_engine
	with engine.connect() as connection:
		transaction = connection.begin()
		connection.execute(
			text(
				"ALTER TABLE public.outbox_events "
				"DISABLE TRIGGER trg_outbox_prevent_processed_regression"
			)
		)
		with pytest.raises(ProgrammingError) as error:
			connection.exec_driver_sql(_readiness_sql("Telemetry"))
		_, message = _postgres_error(error.value)
		assert "trigger is missing, disabled or incorrect" in message
		transaction.rollback()
	_execute_readiness(engine, "Telemetry")


def test_telemetry_contract_rejects_column_level_mcp_payload_access(
	readiness_admin_engine: object,
) -> None:
	engine = readiness_admin_engine
	with engine.connect() as connection:
		transaction = connection.begin()
		connection.execute(
			text(
				"GRANT SELECT(payload) ON public.telemetry_events "
				"TO calmops_mcp_ro"
			)
		)
		with pytest.raises(ProgrammingError) as error:
			connection.exec_driver_sql(_readiness_sql("Telemetry"))
		_, message = _postgres_error(error.value)
		assert "telemetry payloads" in message
		transaction.rollback()
	_execute_readiness(engine, "Telemetry")


def test_telemetry_contract_rejects_runtime_update_privilege(
	readiness_admin_engine: object,
) -> None:
	engine = readiness_admin_engine
	with engine.connect() as connection:
		transaction = connection.begin()
		connection.execute(
			text(
				"GRANT UPDATE ON public.telemetry_events "
				"TO calmops_app_rw"
			)
		)
		with pytest.raises(ProgrammingError) as error:
			connection.exec_driver_sql(_readiness_sql("Telemetry"))
		_, message = _postgres_error(error.value)
		assert "unauthorized telemetry write or DDL privilege" in message
		transaction.rollback()
	_execute_readiness(engine, "Telemetry")
