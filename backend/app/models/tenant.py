"""SQLAlchemy model for tenant ownership."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


DEFAULT_TENANT_ID = uuid.UUID("00000000-0000-4000-8000-000000000001")


class Tenant(Base):
	__tablename__ = "tenants"

	id: Mapped[uuid.UUID] = mapped_column(
		UUID(as_uuid=True),
		primary_key=True,
		default=uuid.uuid4,
	)
	name: Mapped[str] = mapped_column(
		String(128),
		nullable=False,
	)
	created_at: Mapped[datetime] = mapped_column(
		DateTime(timezone=True),
		server_default=func.now(),
		nullable=False,
	)

	__table_args__ = (
		UniqueConstraint("name", name="uq_tenants_name"),
	)
