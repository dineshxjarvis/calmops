"""Add tenant-scoped telemetry persistence, outbox, and receipts.

Revision ID: 3c8d9f4e6a10
Revises: 59ebb7a59cce
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "3c8d9f4e6a10"
down_revision: Union[str, Sequence[str], None] = "59ebb7a59cce"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

DEFAULT_TENANT_ID = "00000000-0000-4000-8000-000000000001"


def _require_timescaledb() -> None:
	op.execute(
		"""
		DO $timescaledb_required$
		BEGIN
			IF NOT EXISTS (
				SELECT 1
				FROM pg_extension
				WHERE extname = 'timescaledb'
			) THEN
				RAISE EXCEPTION
					'TimescaleDB must already be installed before applying this migration';
			END IF;
		END;
		$timescaledb_required$
		"""
	)


def upgrade() -> None:
	_require_timescaledb()

	op.create_table(
		"tenants",
		sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
		sa.Column("name", sa.String(length=128), nullable=False),
		sa.Column(
			"created_at",
			sa.DateTime(timezone=True),
			server_default=sa.text("now()"),
			nullable=False,
		),
		sa.PrimaryKeyConstraint("id"),
		sa.UniqueConstraint("name", name="uq_tenants_name"),
	)
	op.execute(
		sa.text(
			"INSERT INTO tenants (id, name) "
			"VALUES (CAST(:tenant_id AS uuid), 'default')"
		).bindparams(tenant_id=DEFAULT_TENANT_ID)
	)

	op.add_column(
		"services",
		sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=True),
	)
	op.execute(
		sa.text(
			"UPDATE services SET tenant_id = CAST(:tenant_id AS uuid) "
			"WHERE tenant_id IS NULL"
		).bindparams(tenant_id=DEFAULT_TENANT_ID)
	)
	op.alter_column(
		"services",
		"tenant_id",
		existing_type=postgresql.UUID(as_uuid=True),
		server_default=sa.text(f"'{DEFAULT_TENANT_ID}'::uuid"),
		nullable=False,
	)
	op.create_unique_constraint(
		"uq_services_id_tenant",
		"services",
		["id", "tenant_id"],
	)
	op.create_foreign_key(
		"fk_services_tenant",
		"services",
		"tenants",
		["tenant_id"],
		["id"],
		ondelete="RESTRICT",
	)
	op.create_index(
		"ix_services_tenant_id",
		"services",
		["tenant_id"],
		unique=False,
	)

	op.create_table(
		"service_api_keys",
		sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
		sa.Column("public_key_id", sa.String(length=64), nullable=False),
		sa.Column("service_id", postgresql.UUID(as_uuid=True), nullable=False),
		sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
		sa.Column("verifier_hash", sa.String(length=255), nullable=False),
		sa.Column(
			"created_at",
			sa.DateTime(timezone=True),
			server_default=sa.text("now()"),
			nullable=False,
		),
		sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
		sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
		sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
		sa.CheckConstraint(
			"expires_at IS NULL OR expires_at > created_at",
			name="ck_service_api_keys_expiry_after_creation",
		),
		sa.CheckConstraint(
			"revoked_at IS NULL OR revoked_at >= created_at",
			name="ck_service_api_keys_revocation_after_creation",
		),
		sa.CheckConstraint(
			"last_used_at IS NULL OR last_used_at >= created_at",
			name="ck_service_api_keys_last_used_after_creation",
		),
		sa.ForeignKeyConstraint(
			["service_id", "tenant_id"],
			["services.id", "services.tenant_id"],
			name="fk_service_api_keys_service_tenant",
			ondelete="RESTRICT",
		),
		sa.PrimaryKeyConstraint("id"),
		sa.UniqueConstraint(
			"id",
			"service_id",
			"tenant_id",
			name="uq_service_api_keys_identity",
		),
		sa.UniqueConstraint(
			"public_key_id",
			name="uq_service_api_keys_public_key_id",
		),
	)
	op.create_index(
		"ix_service_api_keys_service_id",
		"service_api_keys",
		["service_id"],
		unique=False,
	)

	op.create_table(
		"telemetry_event_keys",
		sa.Column("event_id", postgresql.UUID(as_uuid=True), nullable=False),
		sa.Column("service_id", postgresql.UUID(as_uuid=True), nullable=False),
		sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
		sa.Column("credential_id", postgresql.UUID(as_uuid=True), nullable=False),
		sa.Column("idempotency_key", sa.String(length=128), nullable=False),
		sa.Column("payload_digest", sa.String(length=64), nullable=False),
		sa.Column(
			"canonicalization_version",
			sa.String(length=16),
			nullable=False,
		),
		sa.Column(
			"event_time",
			sa.DateTime(timezone=True),
			nullable=False,
		),
		sa.Column(
			"received_at",
			sa.DateTime(timezone=True),
			nullable=False,
		),
		sa.CheckConstraint(
			"payload_digest ~ '^[0-9a-f]{64}$'",
			name="ck_telemetry_payload_digest",
		),
		sa.CheckConstraint(
			"idempotency_key ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$'",
			name="ck_telemetry_idempotency_key",
		),
		sa.ForeignKeyConstraint(
			["credential_id", "service_id", "tenant_id"],
			[
				"service_api_keys.id",
				"service_api_keys.service_id",
				"service_api_keys.tenant_id",
			],
			name="fk_telemetry_event_keys_credential_owner",
			ondelete="RESTRICT",
		),
		sa.ForeignKeyConstraint(
			["service_id", "tenant_id"],
			["services.id", "services.tenant_id"],
			name="fk_telemetry_event_keys_service_tenant",
			ondelete="RESTRICT",
		),
		sa.PrimaryKeyConstraint("event_id"),
		sa.UniqueConstraint(
			"event_id",
			"event_time",
			"service_id",
			name="uq_telemetry_event_identity",
		),
		sa.UniqueConstraint(
			"event_id",
			"event_time",
			"service_id",
			"tenant_id",
			"credential_id",
			name="uq_telemetry_event_scoped_identity",
		),
		sa.UniqueConstraint(
			"service_id",
			"idempotency_key",
			name="uq_telemetry_service_key",
		),
	)
	op.create_index(
		"ix_telemetry_event_keys_service_time",
		"telemetry_event_keys",
		["service_id", "event_time"],
		unique=False,
	)

	op.create_table(
		"telemetry_events",
		sa.Column("event_time", sa.DateTime(timezone=True), nullable=False),
		sa.Column("event_id", postgresql.UUID(as_uuid=True), nullable=False),
		sa.Column("service_id", postgresql.UUID(as_uuid=True), nullable=False),
		sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
		sa.Column("credential_id", postgresql.UUID(as_uuid=True), nullable=False),
		sa.Column("environment", sa.String(length=50), nullable=False),
		sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
		sa.Column("kind", sa.String(length=32), nullable=False),
		sa.Column("contract_version", sa.String(length=16), nullable=False),
		sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
		sa.CheckConstraint(
			"kind IN ('metric', 'log', 'configuration_change')",
			name="ck_telemetry_kind",
		),
		sa.CheckConstraint(
			"jsonb_typeof(payload) = 'object'",
			name="ck_telemetry_payload_object",
		),
		sa.ForeignKeyConstraint(
			["event_id", "event_time", "service_id"],
			[
				"telemetry_event_keys.event_id",
				"telemetry_event_keys.event_time",
				"telemetry_event_keys.service_id",
			],
			name="fk_telemetry_events_event_key",
			ondelete="RESTRICT",
		),
		sa.ForeignKeyConstraint(
			[
				"event_id",
				"event_time",
				"service_id",
				"tenant_id",
				"credential_id",
			],
			[
				"telemetry_event_keys.event_id",
				"telemetry_event_keys.event_time",
				"telemetry_event_keys.service_id",
				"telemetry_event_keys.tenant_id",
				"telemetry_event_keys.credential_id",
			],
			name="fk_telemetry_events_event_key_scope",
			ondelete="RESTRICT",
		),
		sa.PrimaryKeyConstraint(
			"event_time",
			"event_id",
		),
	)
	op.execute(
		"SELECT create_hypertable("
		"'public.telemetry_events', "
		"'event_time', "
		"chunk_time_interval => INTERVAL '1 day', "
		"create_default_indexes => FALSE)"
	)
	op.create_index(
		"ix_telemetry_service_time",
		"telemetry_events",
		["service_id", sa.text("event_time DESC")],
		unique=False,
	)
	op.create_index(
		"ix_telemetry_service_kind_time",
		"telemetry_events",
		["service_id", "kind", sa.text("event_time DESC")],
		unique=False,
	)
	op.create_index(
		"ix_telemetry_tenant_time",
		"telemetry_events",
		["tenant_id", sa.text("event_time DESC")],
		unique=False,
	)

	op.create_table(
		"outbox_events",
		sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
		sa.Column("event_id", postgresql.UUID(as_uuid=True), nullable=False),
		sa.Column("destination", sa.String(length=100), nullable=False),
		sa.Column("event_type", sa.String(length=100), nullable=False),
		sa.Column("schema_version", sa.String(length=16), nullable=False),
		sa.Column(
			"state",
			sa.String(length=16),
			server_default="pending",
			nullable=False,
		),
		sa.Column(
			"available_at",
			sa.DateTime(timezone=True),
			server_default=sa.text("now()"),
			nullable=False,
		),
		sa.Column(
			"attempt_count",
			sa.Integer(),
			server_default="0",
			nullable=False,
		),
		sa.Column("lease_owner", postgresql.UUID(as_uuid=True), nullable=True),
		sa.Column(
			"lease_generation",
			sa.BigInteger(),
			server_default="0",
			nullable=False,
		),
		sa.Column(
			"lease_expires_at",
			sa.DateTime(timezone=True),
			nullable=True,
		),
		sa.Column("stream_entry_id", sa.String(length=64), nullable=True),
		sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
		sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
		sa.Column("last_error_code", sa.String(length=128), nullable=True),
		sa.Column(
			"created_at",
			sa.DateTime(timezone=True),
			server_default=sa.text("now()"),
			nullable=False,
		),
		sa.Column(
			"updated_at",
			sa.DateTime(timezone=True),
			server_default=sa.text("now()"),
			nullable=False,
		),
		sa.CheckConstraint(
			"state IN ('pending', 'leased', 'published', 'processed', 'dead')",
			name="ck_outbox_state",
		),
		sa.CheckConstraint(
			"attempt_count >= 0 AND lease_generation >= 0",
			name="ck_outbox_counters_nonnegative",
		),
		sa.CheckConstraint(
			"(state = 'leased' AND lease_owner IS NOT NULL "
			"AND lease_expires_at IS NOT NULL) OR "
			"(state <> 'leased' AND lease_owner IS NULL "
			"AND lease_expires_at IS NULL)",
			name="ck_outbox_lease_state",
		),
		sa.CheckConstraint(
			"(state = 'processed' AND processed_at IS NOT NULL) OR "
			"(state <> 'processed' AND processed_at IS NULL)",
			name="ck_outbox_processed_timestamp",
		),
		sa.CheckConstraint(
			"state <> 'published' OR published_at IS NOT NULL",
			name="ck_outbox_published_timestamp",
		),
		sa.CheckConstraint(
			"last_error_code IS NULL OR "
			"last_error_code ~ '^[A-Za-z0-9._:-]{1,128}$'",
			name="ck_outbox_safe_error_code",
		),
		sa.ForeignKeyConstraint(
			["event_id"],
			["telemetry_event_keys.event_id"],
			name="fk_outbox_events_event_key",
			ondelete="RESTRICT",
		),
		sa.PrimaryKeyConstraint("id"),
		sa.UniqueConstraint(
			"event_id",
			"destination",
			name="uq_outbox_event_destination",
		),
	)
	op.create_index(
		"ix_outbox_pending_available",
		"outbox_events",
		["available_at"],
		unique=False,
		postgresql_where=sa.text("state = 'pending'"),
	)
	op.create_index(
		"ix_outbox_expired_lease",
		"outbox_events",
		["lease_expires_at"],
		unique=False,
		postgresql_where=sa.text("state = 'leased'"),
	)
	op.create_index(
		"ix_outbox_published_unprocessed",
		"outbox_events",
		["published_at"],
		unique=False,
		postgresql_where=sa.text("state = 'published'"),
	)

	op.create_table(
		"outbox_attempts",
		sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
		sa.Column("outbox_event_id", postgresql.UUID(as_uuid=True), nullable=False),
		sa.Column("lease_generation", sa.BigInteger(), nullable=False),
		sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
		sa.Column("completed_at", sa.DateTime(timezone=True), nullable=False),
		sa.Column("outcome", sa.String(length=24), nullable=False),
		sa.Column("error_code", sa.String(length=128), nullable=True),
		sa.Column("stream_entry_id", sa.String(length=64), nullable=True),
		sa.CheckConstraint(
			"lease_generation >= 0",
			name="ck_outbox_attempt_generation_nonnegative",
		),
		sa.CheckConstraint(
			"completed_at >= started_at",
			name="ck_outbox_attempt_time_order",
		),
		sa.CheckConstraint(
			"outcome IN ('published', 'failed', 'lease_expired', 'dead')",
			name="ck_outbox_attempt_outcome",
		),
		sa.CheckConstraint(
			"error_code IS NULL OR "
			"error_code ~ '^[A-Za-z0-9._:-]{1,128}$'",
			name="ck_outbox_attempt_safe_error_code",
		),
		sa.ForeignKeyConstraint(
			["outbox_event_id"],
			["outbox_events.id"],
			name="fk_outbox_attempts_event",
			ondelete="RESTRICT",
		),
		sa.PrimaryKeyConstraint("id"),
		sa.UniqueConstraint(
			"outbox_event_id",
			"lease_generation",
			name="uq_outbox_attempt_generation",
		),
	)
	op.create_index(
		"ix_outbox_attempts_event",
		"outbox_attempts",
		["outbox_event_id"],
		unique=False,
	)

	op.create_table(
		"processing_receipts",
		sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
		sa.Column("event_id", postgresql.UUID(as_uuid=True), nullable=False),
		sa.Column("processor_name", sa.String(length=128), nullable=False),
		sa.Column("processor_version", sa.String(length=64), nullable=False),
		sa.Column(
			"completed_at",
			sa.DateTime(timezone=True),
			server_default=sa.text("now()"),
			nullable=False,
		),
		sa.Column("stream_entry_id", sa.String(length=64), nullable=False),
		sa.ForeignKeyConstraint(
			["event_id"],
			["telemetry_event_keys.event_id"],
			name="fk_processing_receipts_event_key",
			ondelete="RESTRICT",
		),
		sa.PrimaryKeyConstraint("id"),
		sa.UniqueConstraint(
			"event_id",
			"processor_name",
			"processor_version",
			name="uq_processing_receipt_identity",
		),
	)

	op.create_table(
		"stream_quarantine",
		sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
		sa.Column("stream_name", sa.String(length=255), nullable=False),
		sa.Column("consumer_group", sa.String(length=128), nullable=False),
		sa.Column("stream_entry_id", sa.String(length=64), nullable=False),
		sa.Column("event_id", postgresql.UUID(as_uuid=True), nullable=True),
		sa.Column("payload_digest", sa.String(length=64), nullable=True),
		sa.Column("error_code", sa.String(length=128), nullable=False),
		sa.Column(
			"created_at",
			sa.DateTime(timezone=True),
			server_default=sa.text("now()"),
			nullable=False,
		),
		sa.Column("redriven_at", sa.DateTime(timezone=True), nullable=True),
		sa.Column("redrive_reason", sa.Text(), nullable=True),
		sa.CheckConstraint(
			"payload_digest IS NULL OR payload_digest ~ '^[0-9a-f]{64}$'",
			name="ck_stream_quarantine_digest",
		),
		sa.CheckConstraint(
			"error_code ~ '^[A-Za-z0-9._:-]{1,128}$'",
			name="ck_stream_quarantine_safe_error_code",
		),
		sa.CheckConstraint(
			"(redriven_at IS NULL AND redrive_reason IS NULL) OR "
			"(redriven_at IS NOT NULL AND redrive_reason IS NOT NULL "
			"AND length(btrim(redrive_reason)) > 0)",
			name="ck_stream_quarantine_redrive_audit",
		),
		sa.ForeignKeyConstraint(
			["event_id"],
			["telemetry_event_keys.event_id"],
			name="fk_stream_quarantine_event_key",
			ondelete="RESTRICT",
		),
		sa.PrimaryKeyConstraint("id"),
		sa.UniqueConstraint(
			"stream_name",
			"consumer_group",
			"stream_entry_id",
			name="uq_stream_quarantine_entry",
		),
	)
	op.create_index(
		"ix_stream_quarantine_event",
		"stream_quarantine",
		["event_id"],
		unique=False,
	)

	op.execute(
		"""
		CREATE FUNCTION public.prevent_outbox_processed_regression()
		RETURNS trigger
		LANGUAGE plpgsql
		AS $$
		BEGIN
			IF OLD.state = 'processed' AND NEW.state <> 'processed' THEN
				RAISE EXCEPTION
					'processed outbox rows cannot transition back to %',
					NEW.state
					USING ERRCODE = 'check_violation';
			END IF;
			RETURN NEW;
		END;
		$$
		"""
	)
	op.execute(
		"""
		CREATE TRIGGER trg_outbox_prevent_processed_regression
		BEFORE UPDATE OF state ON public.outbox_events
		FOR EACH ROW
		EXECUTE FUNCTION public.prevent_outbox_processed_regression()
		"""
	)


def downgrade() -> None:
	op.execute(
		"DROP TRIGGER trg_outbox_prevent_processed_regression "
		"ON public.outbox_events"
	)
	op.execute(
		"DROP FUNCTION public.prevent_outbox_processed_regression()"
	)

	op.drop_index("ix_stream_quarantine_event", table_name="stream_quarantine")
	op.drop_table("stream_quarantine")
	op.drop_table("processing_receipts")
	op.drop_index("ix_outbox_attempts_event", table_name="outbox_attempts")
	op.drop_table("outbox_attempts")
	op.drop_index(
		"ix_outbox_published_unprocessed",
		table_name="outbox_events",
	)
	op.drop_index("ix_outbox_expired_lease", table_name="outbox_events")
	op.drop_index("ix_outbox_pending_available", table_name="outbox_events")
	op.drop_table("outbox_events")
	op.drop_index("ix_telemetry_tenant_time", table_name="telemetry_events")
	op.drop_index(
		"ix_telemetry_service_kind_time",
		table_name="telemetry_events",
	)
	op.drop_index("ix_telemetry_service_time", table_name="telemetry_events")
	op.drop_table("telemetry_events")
	op.drop_index(
		"ix_telemetry_event_keys_service_time",
		table_name="telemetry_event_keys",
	)
	op.drop_table("telemetry_event_keys")
	op.drop_index(
		"ix_service_api_keys_service_id",
		table_name="service_api_keys",
	)
	op.drop_table("service_api_keys")
	op.drop_constraint(
		"fk_services_tenant",
		"services",
		type_="foreignkey",
	)
	op.drop_constraint(
		"uq_services_id_tenant",
		"services",
		type_="unique",
	)
	op.drop_index("ix_services_tenant_id", table_name="services")
	op.drop_column("services", "tenant_id")
	op.drop_table("tenants")
