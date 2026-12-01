import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.models.incident import Incident


def create_incident(db: Session, values: dict[str, Any]) -> Incident:
	incident = Incident(**values)
	db.add(incident)
	db.flush()
	return incident


def get_incident_by_id(db: Session, incident_id: uuid.UUID) -> Incident | None:
	return db.scalar(select(Incident).where(Incident.id == incident_id))


def list_incidents(
	db: Session,
	limit: int,
	offset: int,
	service_id: uuid.UUID | None = None,
	severity: str | None = None,
	status: str | None = None,
) -> tuple[list[Incident], int]:
	criteria: list[ColumnElement[bool]] = []
	if service_id is not None:
		criteria.append(Incident.service_id == service_id)
	if severity is not None:
		criteria.append(Incident.severity == severity)
	if status is not None:
		criteria.append(Incident.status == status)

	total = (
		db.scalar(
			select(func.count()).select_from(Incident).where(*criteria)
		)
		or 0
	)
	incidents = list(
		db.scalars(
			select(Incident)
			.where(*criteria)
			.order_by(Incident.created_at.desc(), Incident.id)
			.offset(offset)
			.limit(limit)
		).all()
	)
	return incidents, total


def get_incidents_by_service(
	db: Session,
	service_id: uuid.UUID,
	limit: int,
	offset: int,
	severity: str | None = None,
	status: str | None = None,
) -> tuple[list[Incident], int]:
	return list_incidents(
		db,
		limit,
		offset,
		service_id=service_id,
		severity=severity,
		status=status,
	)
