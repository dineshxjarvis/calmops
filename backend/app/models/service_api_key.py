"""SQLAlchemy model for service-scoped telemetry credentials."""

import uuid
from datetime import datetime

from sqlalchemy import (
	CheckConstraint,
	DateTime,
	ForeignKeyConstraint,
	Index,
	String,
	UniqueConstraint,
	func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class ServiceAPIKey(Base):
	__tablename__ = "service_api_keys"

	id: Mapped[uuid.UUID] = mapped_column(
		UUID(as_uuid=True),
		primary_key=True,
		default=uuid.uuid4,
	)
	public_key_id: Mapped[str] = mapped_column(
		String(64),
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
	verifier_hash: Mapped[str] = mapped_column(
		String(255),
		nullable=False,
	)
	created_at: Mapped[datetime] = mapped_column(
		DateTime(timezone=True),
		server_default=func.now(),
		nullable=False,
	)
	expires_at: Mapped[datetime | None] = mapped_column(
		DateTime(timezone=True),
		nullable=True,
	)
	revoked_at: Mapped[datetime | None] = mapped_column(
		DateTime(timezone=True),
		nullable=True,
	)
	last_used_at: Mapped[datetime | None] = mapped_column(
		DateTime(timezone=True),
		nullable=True,
	)

	__table_args__ = (
		UniqueConstraint(
			"id",
			"service_id",
			"tenant_id",
			name="uq_service_api_keys_identity",
		),
		UniqueConstraint(
			"public_key_id",
			name="uq_service_api_keys_public_key_id",
		),
		Index("ix_service_api_keys_service_id", "service_id"),
		ForeignKeyConstraint(
			["service_id", "tenant_id"],
			["services.id", "services.tenant_id"],
			name="fk_service_api_keys_service_tenant",
			ondelete="RESTRICT",
		),
		CheckConstraint(
			"expires_at IS NULL OR expires_at > created_at",
			name="ck_service_api_keys_expiry_after_creation",
		),
		CheckConstraint(
			"revoked_at IS NULL OR revoked_at >= created_at",
			name="ck_service_api_keys_revocation_after_creation",
		),
		CheckConstraint(
			"last_used_at IS NULL OR last_used_at >= created_at",
			name="ck_service_api_keys_last_used_after_creation",
		),
	)
