from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.schemas.evidence import (
	EvidenceCreate,
	EvidenceResponse,
	PaginatedEvidenceResponse,
)
from app.services import evidence as evidence_service


router = APIRouter(
	prefix="/api/v1/incidents/{incident_id}/evidence",
	tags=["evidence"],
)


@router.post(
	"",
	response_model=EvidenceResponse,
	status_code=status.HTTP_201_CREATED,
)
def create_evidence(
	incident_id: UUID,
	payload: EvidenceCreate,
	db: Session = Depends(get_db),
) -> EvidenceResponse:
	try:
		evidence = evidence_service.create_evidence(db, incident_id, payload)
	except evidence_service.EvidenceIncidentNotFoundError as error:
		raise HTTPException(
			status_code=status.HTTP_404_NOT_FOUND,
			detail="Incident not found",
		) from error
	except evidence_service.EvidenceConflictError as error:
		raise HTTPException(
			status_code=status.HTTP_409_CONFLICT,
			detail="Evidence resource conflict",
		) from error
	return EvidenceResponse.model_validate(evidence)


@router.get(
	"",
	response_model=PaginatedEvidenceResponse,
	status_code=status.HTTP_200_OK,
)
def list_evidence(
	incident_id: UUID,
	db: Session = Depends(get_db),
	limit: Annotated[int, Query(ge=1, le=100)] = 20,
	offset: Annotated[int, Query(ge=0)] = 0,
) -> PaginatedEvidenceResponse:
	try:
		items, total = evidence_service.list_evidence_by_incident(
			db,
			incident_id,
			limit,
			offset,
		)
	except evidence_service.EvidenceIncidentNotFoundError as error:
		raise HTTPException(
			status_code=status.HTTP_404_NOT_FOUND,
			detail="Incident not found",
		) from error
	return PaginatedEvidenceResponse(
		items=items,
		total=total,
		limit=limit,
		offset=offset,
	)
