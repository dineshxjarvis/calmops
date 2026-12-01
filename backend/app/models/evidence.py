import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, JSON, String, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class Evidence(Base):
	__tablename__ = "evidence"

	id: Mapped[uuid.UUID] = mapped_column(
		UUID(as_uuid=True),
		primary_key=True,
		default=uuid.uuid4,
	)
	incident_id: Mapped[uuid.UUID] = mapped_column(
		UUID(as_uuid=True),
		ForeignKey("incidents.id", ondelete="CASCADE"),
		nullable=False,
		index=True,
	)
	evidence_type: Mapped[str] = mapped_column(
		String(50),
		nullable=False,
	)
	source: Mapped[str] = mapped_column(
		String(150),
		nullable=False,
	)
	content: Mapped[str | None] = mapped_column(
		Text,
		nullable=True,
	)
	metadata_json: Mapped[dict[str, Any]] = mapped_column(
		JSON,
		default=dict,
		server_default="{}",
		nullable=False,
	)
	collected_at: Mapped[datetime] = mapped_column(
		DateTime(timezone=True),
		server_default=func.now(),
		nullable=False,
	)
