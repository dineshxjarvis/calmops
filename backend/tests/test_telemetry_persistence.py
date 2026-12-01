"""Persistence checks for a run-unique disposable migration database."""

import os
import re
import uuid
from pathlib import Path
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, select, text, update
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
				"has_table_privilege('calmops_app_rw', 'public.telemetry_events', 'INSERT'), "
				"has_table_privilege('calmops_mcp_ro', 'public.tenants', 'SELECT'), "
				"has_table_privilege('calmops_mcp_ro', 'public.service_api_keys', 'SELECT'), "
				"has_column_privilege('calmops_mcp_ro', 'public.service_api_keys', "
				"'verifier_hash', 'SELECT'), "
				"has_table_privilege('calmops_mcp_ro', 'public.telemetry_events', 'SELECT')"
			)
		).one()
		assert privileges == (True, True, False, True, True, False, False, False)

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
