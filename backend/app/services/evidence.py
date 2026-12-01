from uuid import UUID

from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.models.evidence import Evidence
from app.repositories import evidence as evidence_repository
from app.schemas.evidence import EvidenceCreate
from app.services import incident as incident_service


class EvidenceIncidentNotFoundError(Exception):
	pass


class EvidenceConflictError(Exception):
	pass


def _postgres_sqlstate(error: DBAPIError) -> str | None:
	sqlstate = getattr(error.orig, "sqlstate", None)
	if sqlstate is not None:
		return sqlstate

	error_args = getattr(error.orig, "args", ())
	if error_args and isinstance(error_args[0], dict):
		return error_args[0].get("C")
	return None


def _ensure_incident_exists(db: Session, incident_id: UUID) -> None:
	try:
		incident_service.get_incident_by_id(db, incident_id)
	except incident_service.IncidentNotFoundError as error:
		raise EvidenceIncidentNotFoundError("Incident not found") from error


def create_evidence(
	db: Session,
	incident_id: UUID,
	payload: EvidenceCreate,
) -> Evidence:
	try:
		with db.begin():
			_ensure_incident_exists(db, incident_id)
			values = payload.model_dump()
			values["incident_id"] = incident_id
			return evidence_repository.create_evidence(db, values)
	except DBAPIError as error:
		sqlstate = _postgres_sqlstate(error)
		if sqlstate == "23503":
			raise EvidenceIncidentNotFoundError("Incident not found") from error
		if sqlstate == "23505":
			raise EvidenceConflictError("Evidence resource conflict") from error
		raise


def list_evidence_by_incident(
	db: Session,
	incident_id: UUID,
	limit: int,
	offset: int,
) -> tuple[list[Evidence], int]:
	_ensure_incident_exists(db, incident_id)
	return evidence_repository.list_evidence_by_incident(
		db,
		incident_id,
		limit,
		offset,
	)
