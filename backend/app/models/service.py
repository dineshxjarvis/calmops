"""SQLAlchemy model for monitored services."""

import uuid
from datetime import datetime

from sqlalchemy import (
	Boolean,
	DateTime,
	ForeignKey,
	ForeignKeyConstraint,
	Index,
	String,
	Text,
	UniqueConstraint,
	func,
	text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.tenant import DEFAULT_TENANT_ID


class Service(Base):
	__tablename__ = "services"

	id: Mapped[uuid.UUID] = mapped_column(
		UUID(as_uuid=True),
		primary_key=True,
		default=uuid.uuid4,
	)
	tenant_id: Mapped[uuid.UUID] = mapped_column(
		UUID(as_uuid=True),
		ForeignKey(
			"tenants.id",
			name="fk_services_tenant",
			ondelete="RESTRICT",
		),
		default=DEFAULT_TENANT_ID,
		server_default=text(f"'{DEFAULT_TENANT_ID}'::uuid"),
		nullable=False,
	)
	name: Mapped[str] = mapped_column(
		String(150),
		unique=True,
		nullable=False,
		index=True,
	)
	description: Mapped[str | None] = mapped_column(
		Text,
		nullable=True,
	)
	environment: Mapped[str] = mapped_column(
		String(50),
		default="development",
		server_default="development",
		nullable=False,
	)
	container_name: Mapped[str | None] = mapped_column(
		String(150),
		unique=True,
		index=True,
		nullable=True,
	)
	is_active: Mapped[bool] = mapped_column(
		Boolean,
		default=True,
		server_default="true",
		nullable=False,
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
		UniqueConstraint("id", "tenant_id", name="uq_services_id_tenant"),
		Index("ix_services_tenant_id", "tenant_id"),
	)
