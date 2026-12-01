from uuid import UUID

from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.models.incident import Incident
from app.repositories import incident as incident_repository
from app.schemas.incident import IncidentCreate
from app.services import service as service_service


class IncidentNotFoundError(Exception):
	pass


class IncidentServiceNotFoundError(Exception):
	pass


class IncidentServiceInactiveError(Exception):
	pass


class IncidentConflictError(Exception):
	pass


def _postgres_sqlstate(error: DBAPIError) -> str | None:
	sqlstate = getattr(error.orig, "sqlstate", None)
	if sqlstate is not None:
		return sqlstate

	error_args = getattr(error.orig, "args", ())
	if error_args and isinstance(error_args[0], dict):
		return error_args[0].get("C")
	return None


def create_incident(db: Session, payload: IncidentCreate) -> Incident:
	try:
		with db.begin():
			try:
				service = service_service.get_service_by_id(
					db,
					payload.service_id,
					for_update=True,
				)
			except service_service.ServiceNotFoundError as error:
				raise IncidentServiceNotFoundError(
					"Referenced service does not exist"
				) from error

			if not service.is_active:
				raise IncidentServiceInactiveError(
					"Incidents can only be created for active services"
				)
			return incident_repository.create_incident(
				db,
				payload.model_dump(),
			)
	except DBAPIError as error:
		sqlstate = _postgres_sqlstate(error)
		if sqlstate == "23503":
			raise IncidentServiceNotFoundError(
				"Referenced service does not exist"
			) from error
		if sqlstate == "23505":
			raise IncidentConflictError(
				"An incident with this identifier already exists"
			) from error
		raise


def get_incident_by_id(db: Session, incident_id: UUID) -> Incident:
	incident = incident_repository.get_incident_by_id(db, incident_id)
	if incident is None:
		raise IncidentNotFoundError
	return incident


def list_incidents(
	db: Session,
	limit: int,
	offset: int,
	service_id: UUID | None = None,
	severity: str | None = None,
	status: str | None = None,
) -> tuple[list[Incident], int]:
	if service_id is not None:
		try:
			service_service.get_service_by_id(db, service_id)
		except service_service.ServiceNotFoundError as error:
			raise IncidentServiceNotFoundError(
				"Referenced service does not exist"
			) from error
		return incident_repository.get_incidents_by_service(
			db,
			service_id,
			limit,
			offset,
			severity=severity,
			status=status,
		)
	return incident_repository.list_incidents(
		db,
		limit,
		offset,
		severity=severity,
		status=status,
	)
