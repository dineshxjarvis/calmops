from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


IncidentSeverity = Literal["low", "medium", "high", "critical"]
IncidentStatus = Literal[
	"open",
	"acknowledged",
	"investigating",
	"resolved",
	"closed",
]

IncidentTitle = Annotated[
	str,
	StringConstraints(strip_whitespace=True, min_length=1, max_length=250),
]
IncidentFingerprint = Annotated[
	str | None,
	StringConstraints(strip_whitespace=True, min_length=1, max_length=128),
]


class IncidentCreate(BaseModel):
	model_config = ConfigDict(extra="forbid")

	service_id: UUID
	title: IncidentTitle
	description: str | None = None
	severity: IncidentSeverity = "medium"
	status: Literal["open"] = "open"
	fingerprint: IncidentFingerprint = None


class IncidentResponse(BaseModel):
	model_config = ConfigDict(from_attributes=True)

	id: UUID
	service_id: UUID
	title: str
	description: str | None
	severity: IncidentSeverity
	status: IncidentStatus
	fingerprint: str | None
	detected_at: datetime
	resolved_at: datetime | None
	created_at: datetime


class PaginatedIncidentResponse(BaseModel):
	items: list[IncidentResponse]
	total: int = Field(ge=0)
	limit: int = Field(ge=1, le=100)
	offset: int = Field(ge=0)
