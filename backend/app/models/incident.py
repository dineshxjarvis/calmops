"""SQLAlchemy model for service incidents."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class Incident(Base):
	__tablename__ = "incidents"

	id: Mapped[uuid.UUID] = mapped_column(
		UUID(as_uuid=True),
		primary_key=True,
		default=uuid.uuid4,
	)
	service_id: Mapped[uuid.UUID] = mapped_column(
		UUID(as_uuid=True),
		ForeignKey("services.id", ondelete="RESTRICT"),
		nullable=False,
		index=True,
	)
	title: Mapped[str] = mapped_column(
		String(250),
		nullable=False,
	)
	description: Mapped[str | None] = mapped_column(
		Text,
		nullable=True,
	)
	severity: Mapped[str] = mapped_column(
		String(20),
		default="medium",
		server_default="medium",
		nullable=False,
	)
	status: Mapped[str] = mapped_column(
		String(30),
		default="open",
		server_default="open",
		nullable=False,
		index=True,
	)
	fingerprint: Mapped[str | None] = mapped_column(
		String(128),
		nullable=True,
		index=True,
	)
	detected_at: Mapped[datetime] = mapped_column(
		DateTime(timezone=True),
		server_default=func.now(),
		nullable=False,
	)
	resolved_at: Mapped[datetime | None] = mapped_column(
		DateTime(timezone=True),
		nullable=True,
	)
	created_at: Mapped[datetime] = mapped_column(
		DateTime(timezone=True),
		server_default=func.now(),
		nullable=False,
	)

	__table_args__ = (
		Index("ix_incidents_service_status", "service_id", "status"),
	)
