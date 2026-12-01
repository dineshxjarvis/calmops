import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.models.service import Service


def create_service(db: Session, values: dict[str, Any]) -> Service:
	service = Service(**values)
	db.add(service)
	db.flush()
	return service


def get_service_by_id(
	db: Session,
	service_id: uuid.UUID,
	*,
	for_update: bool = False,
) -> Service | None:
	statement = select(Service).where(Service.id == service_id)
	if for_update:
		statement = statement.with_for_update()
	return db.scalar(statement)


def get_service_by_name(db: Session, name: str) -> Service | None:
	return db.scalar(select(Service).where(Service.name == name))


def get_service_by_container_name(
	db: Session,
	container_name: str,
) -> Service | None:
	return db.scalar(
		select(Service).where(Service.container_name == container_name)
	)


def list_services(
	db: Session,
	limit: int,
	offset: int,
	is_active: bool | None = None,
	environment: str | None = None,
) -> tuple[list[Service], int]:
	criteria: list[ColumnElement[bool]] = []
	if is_active is not None:
		criteria.append(Service.is_active == is_active)
	if environment is not None:
		criteria.append(Service.environment == environment)

	total = (
		db.scalar(
			select(func.count()).select_from(Service).where(*criteria)
		)
		or 0
	)
	services = list(
		db.scalars(
			select(Service)
			.where(*criteria)
			.order_by(Service.created_at.desc(), Service.id)
			.offset(offset)
			.limit(limit)
		).all()
	)
	return services, total


def update_service(
	db: Session,
	service: Service,
	values: dict[str, Any],
) -> Service:
	for field, value in values.items():
		setattr(service, field, value)
	db.flush()
	return service


def deactivate_service(db: Session, service: Service) -> Service:
	service.is_active = False
	db.flush()
	return service
