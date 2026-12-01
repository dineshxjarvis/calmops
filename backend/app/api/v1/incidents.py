from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status as http_status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.schemas.incident import (
	IncidentCreate,
	IncidentResponse,
	IncidentSeverity,
	IncidentStatus,
	PaginatedIncidentResponse,
)
from app.services import incident as incident_service


router = APIRouter(prefix="/api/v1/incidents", tags=["incidents"])


@router.post(
	"",
	response_model=IncidentResponse,
	status_code=http_status.HTTP_201_CREATED,
)
def create_incident(
	payload: IncidentCreate,
	db: Session = Depends(get_db),
) -> IncidentResponse:
	try:
		incident = incident_service.create_incident(db, payload)
		return IncidentResponse.model_validate(incident)
	except incident_service.IncidentServiceNotFoundError as error:
		raise HTTPException(
			status_code=http_status.HTTP_404_NOT_FOUND,
			detail="Service not found",
		) from error
	except incident_service.IncidentServiceInactiveError as error:
		raise HTTPException(
			status_code=http_status.HTTP_409_CONFLICT,
			detail=str(error),
		) from error
	except incident_service.IncidentConflictError as error:
		raise HTTPException(
			status_code=http_status.HTTP_409_CONFLICT,
			detail="Incident resource conflict",
		) from error


@router.get(
	"",
	response_model=PaginatedIncidentResponse,
	status_code=http_status.HTTP_200_OK,
)
def list_incidents(
	db: Session = Depends(get_db),
	limit: Annotated[int, Query(ge=1, le=100)] = 20,
	offset: Annotated[int, Query(ge=0)] = 0,
	service_id: UUID | None = None,
	severity: IncidentSeverity | None = None,
	status: IncidentStatus | None = None,
) -> PaginatedIncidentResponse:
	try:
		items, total = incident_service.list_incidents(
			db,
			limit,
			offset,
			service_id=service_id,
			severity=severity,
			status=status,
		)
	except incident_service.IncidentServiceNotFoundError as error:
		raise HTTPException(
			status_code=http_status.HTTP_404_NOT_FOUND,
			detail="Service not found",
		) from error

	return PaginatedIncidentResponse(
		items=items,
		total=total,
		limit=limit,
		offset=offset,
	)


@router.get(
	"/{incident_id}",
	response_model=IncidentResponse,
	status_code=http_status.HTTP_200_OK,
)
def get_incident(
	incident_id: UUID,
	db: Session = Depends(get_db),
) -> IncidentResponse:
	try:
		incident = incident_service.get_incident_by_id(db, incident_id)
	except incident_service.IncidentNotFoundError as error:
		raise HTTPException(
			status_code=http_status.HTTP_404_NOT_FOUND,
			detail="Incident not found",
		) from error
	return IncidentResponse.model_validate(incident)
