from uuid import UUID

from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.models.service import Service
from app.repositories import service as service_repository
from app.schemas.service import ServiceCreate, ServiceUpdate


class ServiceNotFoundError(Exception):
	pass


class ServiceConflictError(Exception):
	pass


def _is_unique_violation(error: DBAPIError) -> bool:
	sqlstate = getattr(error.orig, "sqlstate", None)
	if sqlstate == "23505":
		return True

	error_args = getattr(error.orig, "args", ())
	if error_args and isinstance(error_args[0], dict):
		return error_args[0].get("C") == "23505"
	return False


def _raise_unique_conflict(error: DBAPIError) -> None:
	if _is_unique_violation(error):
		raise ServiceConflictError(
			"A service with this name or container name already exists"
		) from error


def create_service(db: Session, payload: ServiceCreate) -> Service:
	values = payload.model_dump()
	try:
		with db.begin():
			if service_repository.get_service_by_name(db, payload.name):
				raise ServiceConflictError("A service with this name already exists")
			if (
				payload.container_name
				and service_repository.get_service_by_container_name(
					db,
					payload.container_name,
				)
			):
				raise ServiceConflictError(
					"A service with this container name already exists"
				)
			return service_repository.create_service(db, values)
	except DBAPIError as error:
		_raise_unique_conflict(error)
		raise


def get_service_by_id(
	db: Session,
	service_id: UUID,
	*,
	for_update: bool = False,
) -> Service:
	service = service_repository.get_service_by_id(
		db,
		service_id,
		for_update=for_update,
	)
	if service is None:
		raise ServiceNotFoundError
	return service


def list_services(
	db: Session,
	limit: int,
	offset: int,
	is_active: bool | None = None,
	environment: str | None = None,
) -> tuple[list[Service], int]:
	return service_repository.list_services(
		db,
		limit,
		offset,
		is_active=is_active,
		environment=environment,
	)


def update_service(
	db: Session,
	service_id: UUID,
	payload: ServiceUpdate,
) -> Service:
	values = payload.model_dump(exclude_unset=True)
	try:
		with db.begin():
			service = service_repository.get_service_by_id(db, service_id)
			if service is None:
				raise ServiceNotFoundError

			name = values.get("name")
			if name is not None:
				existing = service_repository.get_service_by_name(db, name)
				if existing is not None and existing.id != service.id:
					raise ServiceConflictError(
						"A service with this name already exists"
					)

			container_name = values.get("container_name")
			if container_name is not None:
				existing = service_repository.get_service_by_container_name(
					db,
					container_name,
				)
				if existing is not None and existing.id != service.id:
					raise ServiceConflictError(
						"A service with this container name already exists"
					)

			return service_repository.update_service(db, service, values)
	except DBAPIError as error:
		_raise_unique_conflict(error)
		raise


def deactivate_service(db: Session, service_id: UUID) -> Service:
	with db.begin():
		service = service_repository.get_service_by_id(db, service_id)
		if service is None:
			raise ServiceNotFoundError
		if service.is_active:
			return service_repository.deactivate_service(db, service)
		return service
