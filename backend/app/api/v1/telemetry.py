from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from app.core.database import get_db
from app.schemas.telemetry import TelemetryBatch, TelemetryIngestResponse
from app.services.telemetry import IngestionBackpressureError, ingest
from app.services.telemetry_auth import AuthenticationError
from app.repositories.telemetry import IdempotencyConflict

router = APIRouter(
	prefix="/api/v1/telemetry",
	tags=["telemetry"],
	max_body_size=1024 * 1024,
)
MAX_BODY = 1024 * 1024

@router.post(
	"/ingest",
	status_code=202,
	response_model=TelemetryIngestResponse,
	max_body_size=MAX_BODY,
)
def ingest_telemetry(
	batch: TelemetryBatch,
	authorization: Annotated[str | None, Header(alias="Authorization")] = None,
	db: Session = Depends(get_db),
) -> TelemetryIngestResponse:
    if not authorization:
        raise HTTPException(401, 'Invalid service credential', headers={'WWW-Authenticate': 'Bearer'})
    try:
        return ingest(db, authorization, batch)
    except AuthenticationError:
        raise HTTPException(401, 'Invalid service credential', headers={'WWW-Authenticate': 'Bearer'}) from None
    except IdempotencyConflict:
        raise HTTPException(409, 'Idempotency key conflicts with existing event') from None
    except IngestionBackpressureError:
        raise HTTPException(503, 'Telemetry ingestion is temporarily at capacity', headers={'Retry-After': '5'}) from None
    except (ValidationError, ValueError):
        raise HTTPException(422, 'Invalid telemetry batch') from None
    except SQLAlchemyError:
        raise HTTPException(503, 'Telemetry persistence unavailable', headers={'Retry-After': '5'}) from None
