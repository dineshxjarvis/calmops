import json
from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import (
	BaseModel,
	ConfigDict,
	Field,
	JsonValue,
	StringConstraints,
	field_validator,
)


EvidenceType = Annotated[
	str,
	StringConstraints(strip_whitespace=True, min_length=1, max_length=50),
]
EvidenceSource = Annotated[
	str,
	StringConstraints(strip_whitespace=True, min_length=1, max_length=150),
]
EvidenceContent = Annotated[
	str | None,
	StringConstraints(max_length=100_000),
]


class EvidenceCreate(BaseModel):
	model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

	evidence_type: EvidenceType
	source: EvidenceSource
	content: EvidenceContent = None
	metadata_json: dict[str, JsonValue] = Field(
		default_factory=dict,
		max_length=100,
	)

	@field_validator("content")
	@classmethod
	def reject_blank_content(cls, value: str | None) -> str | None:
		if value is not None and not value.strip():
			raise ValueError("content cannot be blank")
		return value

	@field_validator("metadata_json")
	@classmethod
	def validate_metadata_size(
		cls,
		value: dict[str, JsonValue],
	) -> dict[str, JsonValue]:
		encoded = json.dumps(
			value,
			ensure_ascii=False,
			allow_nan=False,
			separators=(",", ":"),
		).encode("utf-8")
		if len(encoded) > 65_536:
			raise ValueError("metadata_json must not exceed 65536 bytes")
		return value


class EvidenceResponse(BaseModel):
	model_config = ConfigDict(from_attributes=True)

	id: UUID
	incident_id: UUID
	evidence_type: str
	source: str
	content: str | None
	metadata_json: dict[str, JsonValue]
	collected_at: datetime


class PaginatedEvidenceResponse(BaseModel):
	items: list[EvidenceResponse]
	total: int = Field(ge=0)
	limit: int = Field(ge=1, le=100)
	offset: int = Field(ge=0)
