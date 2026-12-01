import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.evidence import Evidence


def create_evidence(db: Session, values: dict[str, Any]) -> Evidence:
	evidence = Evidence(**values)
	db.add(evidence)
	db.flush()
	return evidence


def list_evidence_by_incident(
	db: Session,
	incident_id: uuid.UUID,
	limit: int,
	offset: int,
) -> tuple[list[Evidence], int]:
	total = (
		db.scalar(
			select(func.count())
			.select_from(Evidence)
			.where(Evidence.incident_id == incident_id)
		)
		or 0
	)
	items = list(
		db.scalars(
			select(Evidence)
			.where(Evidence.incident_id == incident_id)
			.order_by(Evidence.collected_at.desc(), Evidence.id)
			.offset(offset)
			.limit(limit)
		).all()
	)
	return items, total
