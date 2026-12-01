from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.schemas.service import (
	PaginatedServiceResponse,
	ServiceCreate,
	ServiceResponse,
	ServiceUpdate,
)
from app.services import service as service_service


router = APIRouter(prefix="/api/v1/services", tags=["services"])


@router.post(
	"",
	response_model=ServiceResponse,
	status_code=status.HTTP_201_CREATED,
)
def create_service(
	payload: ServiceCreate,
	db: Session = Depends(get_db),
) -> ServiceResponse:
	try:
		service = service_service.create_service(db, payload)
		return ServiceResponse.model_validate(service)
	except service_service.ServiceConflictError as error:
		raise HTTPException(
			status_code=status.HTTP_409_CONFLICT,
			detail=str(error),
		) from error


@router.get(
	"",
	response_model=PaginatedServiceResponse,
	status_code=status.HTTP_200_OK,
)
def list_services(
	db: Session = Depends(get_db),
	limit: Annotated[int, Query(ge=1, le=100)] = 20,
	offset: Annotated[int, Query(ge=0)] = 0,
	is_active: bool | None = None,
	environment: Annotated[str | None, Query(min_length=1, max_length=50)] = None,
) -> PaginatedServiceResponse:
	items, total = service_service.list_services(
		db,
		limit,
		offset,
		is_active=is_active,
		environment=environment,
	)
	return PaginatedServiceResponse(
		items=items,
		total=total,
		limit=limit,
		offset=offset,
	)


@router.get(
	"/{service_id}",
	response_model=ServiceResponse,
	status_code=status.HTTP_200_OK,
)
def get_service(
	service_id: UUID,
	db: Session = Depends(get_db),
) -> ServiceResponse:
	try:
		service = service_service.get_service_by_id(db, service_id)
		return ServiceResponse.model_validate(service)
	except service_service.ServiceNotFoundError as error:
		raise HTTPException(
			status_code=status.HTTP_404_NOT_FOUND,
			detail="Service not found",
		) from error


@router.patch(
	"/{service_id}",
	response_model=ServiceResponse,
	status_code=status.HTTP_200_OK,
)
def update_service(
	service_id: UUID,
	payload: ServiceUpdate,
	db: Session = Depends(get_db),
) -> ServiceResponse:
	try:
		service = service_service.update_service(db, service_id, payload)
		return ServiceResponse.model_validate(service)
	except service_service.ServiceNotFoundError as error:
		raise HTTPException(
			status_code=status.HTTP_404_NOT_FOUND,
			detail="Service not found",
		) from error
	except service_service.ServiceConflictError as error:
		raise HTTPException(
			status_code=status.HTTP_409_CONFLICT,
			detail=str(error),
		) from error


@router.post(
	"/{service_id}/deactivate",
	response_model=ServiceResponse,
	status_code=status.HTTP_200_OK,
)
def deactivate_service(
	service_id: UUID,
	db: Session = Depends(get_db),
) -> ServiceResponse:
	try:
		service = service_service.deactivate_service(db, service_id)
		return ServiceResponse.model_validate(service)
	except service_service.ServiceNotFoundError as error:
		raise HTTPException(
			status_code=status.HTTP_404_NOT_FOUND,
			detail="Service not found",
		) from error
