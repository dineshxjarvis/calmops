"""SQLAlchemy models for telemetry persistence and delivery state."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
	BigInteger,
	CheckConstraint,
	DateTime,
	ForeignKey,
	ForeignKeyConstraint,
	Index,
	Integer,
	String,
	Text,
	UniqueConstraint,
	func,
	text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class TelemetryEventKey(Base):
	__tablename__ = "telemetry_event_keys"

	event_id: Mapped[uuid.UUID] = mapped_column(
		UUID(as_uuid=True),
		primary_key=True,
		default=uuid.uuid4,
	)
	service_id: Mapped[uuid.UUID] = mapped_column(
		UUID(as_uuid=True),
		nullable=False,
	)
	tenant_id: Mapped[uuid.UUID] = mapped_column(
		UUID(as_uuid=True),
		nullable=False,
	)
	credential_id: Mapped[uuid.UUID] = mapped_column(
		UUID(as_uuid=True),
		nullable=False,
	)
	idempotency_key: Mapped[str] = mapped_column(
		String(128),
		nullable=False,
	)
	payload_digest: Mapped[str] = mapped_column(
		String(64),
		nullable=False,
	)
	canonicalization_version: Mapped[str] = mapped_column(
		String(16),
		nullable=False,
	)
	event_time: Mapped[datetime] = mapped_column(
		DateTime(timezone=True),
		nullable=False,
	)
	received_at: Mapped[datetime] = mapped_column(
		DateTime(timezone=True),
		nullable=False,
	)

	__table_args__ = (
		UniqueConstraint(
			"service_id",
			"idempotency_key",
			name="uq_telemetry_service_key",
		),
		UniqueConstraint(
			"event_id",
			"event_time",
			"service_id",
			name="uq_telemetry_event_identity",
		),
		UniqueConstraint(
			"event_id",
			"event_time",
			"service_id",
			"tenant_id",
			"credential_id",
			name="uq_telemetry_event_scoped_identity",
		),
		ForeignKeyConstraint(
			["service_id", "tenant_id"],
			["services.id", "services.tenant_id"],
			name="fk_telemetry_event_keys_service_tenant",
			ondelete="RESTRICT",
		),
		ForeignKeyConstraint(
			["credential_id", "service_id", "tenant_id"],
			[
				"service_api_keys.id",
				"service_api_keys.service_id",
				"service_api_keys.tenant_id",
			],
			name="fk_telemetry_event_keys_credential_owner",
			ondelete="RESTRICT",
		),
		CheckConstraint(
			"payload_digest ~ '^[0-9a-f]{64}$'",
			name="ck_telemetry_payload_digest",
		),
		CheckConstraint(
			"idempotency_key ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$'",
			name="ck_telemetry_idempotency_key",
		),
		Index(
			"ix_telemetry_event_keys_service_time",
			"service_id",
			"event_time",
		),
	)


class TelemetryEvent(Base):
	__tablename__ = "telemetry_events"

	event_time: Mapped[datetime] = mapped_column(
		DateTime(timezone=True),
		primary_key=True,
		nullable=False,
	)
	event_id: Mapped[uuid.UUID] = mapped_column(
		UUID(as_uuid=True),
		primary_key=True,
		nullable=False,
	)
	service_id: Mapped[uuid.UUID] = mapped_column(
		UUID(as_uuid=True),
		nullable=False,
	)
	tenant_id: Mapped[uuid.UUID] = mapped_column(
		UUID(as_uuid=True),
		nullable=False,
	)
	credential_id: Mapped[uuid.UUID] = mapped_column(
		UUID(as_uuid=True),
		nullable=False,
	)
	environment: Mapped[str] = mapped_column(
		String(50),
		nullable=False,
	)
	received_at: Mapped[datetime] = mapped_column(
		DateTime(timezone=True),
		nullable=False,
	)
	kind: Mapped[str] = mapped_column(
		String(32),
		nullable=False,
	)
	contract_version: Mapped[str] = mapped_column(
		String(16),
		nullable=False,
	)
	payload: Mapped[dict[str, Any]] = mapped_column(
		JSONB,
		nullable=False,
	)

	__table_args__ = (
		ForeignKeyConstraint(
			["event_id", "event_time", "service_id"],
			[
				"telemetry_event_keys.event_id",
				"telemetry_event_keys.event_time",
				"telemetry_event_keys.service_id",
			],
			name="fk_telemetry_events_event_key",
			ondelete="RESTRICT",
		),
		ForeignKeyConstraint(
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
		CheckConstraint(
			"kind IN ('metric', 'log', 'configuration_change')",
			name="ck_telemetry_kind",
		),
		CheckConstraint(
			"jsonb_typeof(payload) = 'object'",
			name="ck_telemetry_payload_object",
		),
		Index(
			"ix_telemetry_service_time",
			"service_id",
			text("event_time DESC"),
		),
		Index(
			"ix_telemetry_service_kind_time",
			"service_id",
			"kind",
			text("event_time DESC"),
		),
		Index(
			"ix_telemetry_tenant_time",
			"tenant_id",
			text("event_time DESC"),
		),
	)


class OutboxEvent(Base):
	__tablename__ = "outbox_events"

	id: Mapped[uuid.UUID] = mapped_column(
		UUID(as_uuid=True),
		primary_key=True,
		default=uuid.uuid4,
	)
	event_id: Mapped[uuid.UUID] = mapped_column(
		UUID(as_uuid=True),
		ForeignKey(
			"telemetry_event_keys.event_id",
			name="fk_outbox_events_event_key",
			ondelete="RESTRICT",
		),
		nullable=False,
	)
	destination: Mapped[str] = mapped_column(String(100), nullable=False)
	event_type: Mapped[str] = mapped_column(String(100), nullable=False)
	schema_version: Mapped[str] = mapped_column(String(16), nullable=False)
	state: Mapped[str] = mapped_column(
		String(16),
		default="pending",
		server_default="pending",
		nullable=False,
	)
	available_at: Mapped[datetime] = mapped_column(
		DateTime(timezone=True),
		server_default=func.now(),
		nullable=False,
	)
	attempt_count: Mapped[int] = mapped_column(
		Integer,
		default=0,
		server_default="0",
		nullable=False,
	)
	lease_owner: Mapped[uuid.UUID | None] = mapped_column(
		UUID(as_uuid=True),
		nullable=True,
	)
	lease_generation: Mapped[int] = mapped_column(
		BigInteger,
		default=0,
		server_default="0",
		nullable=False,
	)
	lease_expires_at: Mapped[datetime | None] = mapped_column(
		DateTime(timezone=True),
		nullable=True,
	)
	stream_entry_id: Mapped[str | None] = mapped_column(
		String(64),
		nullable=True,
	)
	published_at: Mapped[datetime | None] = mapped_column(
		DateTime(timezone=True),
		nullable=True,
	)
	processed_at: Mapped[datetime | None] = mapped_column(
		DateTime(timezone=True),
		nullable=True,
	)
	last_error_code: Mapped[str | None] = mapped_column(
		String(128),
		nullable=True,
	)
	created_at: Mapped[datetime] = mapped_column(
		DateTime(timezone=True),
		server_default=func.now(),
		nullable=False,
	)
	updated_at: Mapped[datetime] = mapped_column(
		DateTime(timezone=True),
		server_default=func.now(),
		onupdate=func.now(),
		nullable=False,
	)

	__table_args__ = (
		UniqueConstraint(
			"event_id",
			"destination",
			name="uq_outbox_event_destination",
		),
		CheckConstraint(
			"state IN ('pending', 'leased', 'published', 'processed', 'dead')",
			name="ck_outbox_state",
		),
		CheckConstraint(
			"attempt_count >= 0 AND lease_generation >= 0",
			name="ck_outbox_counters_nonnegative",
		),
		CheckConstraint(
			"(state = 'leased' AND lease_owner IS NOT NULL "
			"AND lease_expires_at IS NOT NULL) OR "
			"(state <> 'leased' AND lease_owner IS NULL "
			"AND lease_expires_at IS NULL)",
			name="ck_outbox_lease_state",
		),
		CheckConstraint(
			"(state = 'processed' AND processed_at IS NOT NULL) OR "
			"(state <> 'processed' AND processed_at IS NULL)",
			name="ck_outbox_processed_timestamp",
		),
		CheckConstraint(
			"state <> 'published' OR published_at IS NOT NULL",
			name="ck_outbox_published_timestamp",
		),
		CheckConstraint(
			"last_error_code IS NULL OR "
			"last_error_code ~ '^[A-Za-z0-9._:-]{1,128}$'",
			name="ck_outbox_safe_error_code",
		),
		Index(
			"ix_outbox_pending_available",
			"available_at",
			postgresql_where=text("state = 'pending'"),
		),
		Index(
			"ix_outbox_expired_lease",
			"lease_expires_at",
			postgresql_where=text("state = 'leased'"),
		),
		Index(
			"ix_outbox_published_unprocessed",
			"published_at",
			postgresql_where=text("state = 'published'"),
		),
	)


class OutboxAttempt(Base):
	__tablename__ = "outbox_attempts"

	id: Mapped[uuid.UUID] = mapped_column(
		UUID(as_uuid=True),
		primary_key=True,
		default=uuid.uuid4,
	)
	outbox_event_id: Mapped[uuid.UUID] = mapped_column(
		UUID(as_uuid=True),
		ForeignKey(
			"outbox_events.id",
			name="fk_outbox_attempts_event",
			ondelete="RESTRICT",
		),
		nullable=False,
	)
	lease_generation: Mapped[int] = mapped_column(BigInteger, nullable=False)
	started_at: Mapped[datetime] = mapped_column(
		DateTime(timezone=True),
		nullable=False,
	)
	completed_at: Mapped[datetime] = mapped_column(
		DateTime(timezone=True),
		nullable=False,
	)
	outcome: Mapped[str] = mapped_column(String(24), nullable=False)
	error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
	stream_entry_id: Mapped[str | None] = mapped_column(
		String(64),
		nullable=True,
	)

	__table_args__ = (
		UniqueConstraint(
			"outbox_event_id",
			"lease_generation",
			name="uq_outbox_attempt_generation",
		),
		CheckConstraint(
			"lease_generation >= 0",
			name="ck_outbox_attempt_generation_nonnegative",
		),
		CheckConstraint(
			"completed_at >= started_at",
			name="ck_outbox_attempt_time_order",
		),
		CheckConstraint(
			"outcome IN ('published', 'failed', 'lease_expired', 'dead')",
			name="ck_outbox_attempt_outcome",
		),
		CheckConstraint(
			"error_code IS NULL OR "
			"error_code ~ '^[A-Za-z0-9._:-]{1,128}$'",
			name="ck_outbox_attempt_safe_error_code",
		),
		Index("ix_outbox_attempts_event", "outbox_event_id"),
	)


class ProcessingReceipt(Base):
	__tablename__ = "processing_receipts"

	id: Mapped[uuid.UUID] = mapped_column(
		UUID(as_uuid=True),
		primary_key=True,
		default=uuid.uuid4,
	)
	event_id: Mapped[uuid.UUID] = mapped_column(
		UUID(as_uuid=True),
		ForeignKey(
			"telemetry_event_keys.event_id",
			name="fk_processing_receipts_event_key",
			ondelete="RESTRICT",
		),
		nullable=False,
	)
	processor_name: Mapped[str] = mapped_column(String(128), nullable=False)
	processor_version: Mapped[str] = mapped_column(String(64), nullable=False)
	completed_at: Mapped[datetime] = mapped_column(
		DateTime(timezone=True),
		server_default=func.now(),
		nullable=False,
	)
	stream_entry_id: Mapped[str] = mapped_column(String(64), nullable=False)

	__table_args__ = (
		UniqueConstraint(
			"event_id",
			"processor_name",
			"processor_version",
			name="uq_processing_receipt_identity",
		),
	)


class StreamQuarantine(Base):
	__tablename__ = "stream_quarantine"

	id: Mapped[uuid.UUID] = mapped_column(
		UUID(as_uuid=True),
		primary_key=True,
		default=uuid.uuid4,
	)
	stream_name: Mapped[str] = mapped_column(String(255), nullable=False)
	consumer_group: Mapped[str] = mapped_column(String(128), nullable=False)
	stream_entry_id: Mapped[str] = mapped_column(String(64), nullable=False)
	event_id: Mapped[uuid.UUID | None] = mapped_column(
		UUID(as_uuid=True),
		ForeignKey(
			"telemetry_event_keys.event_id",
			name="fk_stream_quarantine_event_key",
			ondelete="RESTRICT",
		),
		nullable=True,
	)
	payload_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
	error_code: Mapped[str] = mapped_column(String(128), nullable=False)
	created_at: Mapped[datetime] = mapped_column(
		DateTime(timezone=True),
		server_default=func.now(),
		nullable=False,
	)
	redriven_at: Mapped[datetime | None] = mapped_column(
		DateTime(timezone=True),
		nullable=True,
	)
	redrive_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

	__table_args__ = (
		UniqueConstraint(
			"stream_name",
			"consumer_group",
			"stream_entry_id",
			name="uq_stream_quarantine_entry",
		),
		CheckConstraint(
			"payload_digest IS NULL OR payload_digest ~ '^[0-9a-f]{64}$'",
			name="ck_stream_quarantine_digest",
		),
		CheckConstraint(
			"error_code ~ '^[A-Za-z0-9._:-]{1,128}$'",
			name="ck_stream_quarantine_safe_error_code",
		),
		CheckConstraint(
			"(redriven_at IS NULL AND redrive_reason IS NULL) OR "
			"(redriven_at IS NOT NULL AND redrive_reason IS NOT NULL "
			"AND length(btrim(redrive_reason)) > 0)",
			name="ck_stream_quarantine_redrive_audit",
		),
		Index("ix_stream_quarantine_event", "event_id"),
	)
