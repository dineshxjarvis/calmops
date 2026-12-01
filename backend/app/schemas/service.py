from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


ServiceName = Annotated[
	str,
	StringConstraints(strip_whitespace=True, min_length=1, max_length=150),
]
ServiceEnvironment = Annotated[
	str,
	StringConstraints(strip_whitespace=True, min_length=1, max_length=50),
]
ContainerName = Annotated[
	str | None,
	StringConstraints(strip_whitespace=True, min_length=1, max_length=150),
]


class ServiceCreate(BaseModel):
	model_config = ConfigDict(extra="forbid")

	name: ServiceName
	description: str | None = None
	environment: ServiceEnvironment = "development"
	container_name: ContainerName = None


class ServiceUpdate(BaseModel):
	model_config = ConfigDict(extra="forbid")

	name: ServiceName | None = None
	description: str | None = None
	environment: ServiceEnvironment | None = None
	container_name: ContainerName = None

	@model_validator(mode="before")
	@classmethod
	def reject_null_required_fields(cls, value: Any) -> Any:
		if isinstance(value, dict):
			for field in ("name", "environment"):
				if field in value and value[field] is None:
					raise ValueError(f"{field} cannot be null")
		return value

	@model_validator(mode="after")
	def require_at_least_one_field(self) -> "ServiceUpdate":
		if not self.model_fields_set:
			raise ValueError("At least one field must be provided")
		return self


class ServiceResponse(BaseModel):
	model_config = ConfigDict(from_attributes=True)

	id: UUID
	name: str
	description: str | None
	environment: str
	container_name: str | None
	is_active: bool
	created_at: datetime
	updated_at: datetime


class PaginatedServiceResponse(BaseModel):
	items: list[ServiceResponse]
	total: int = Field(ge=0)
	limit: int = Field(ge=1, le=100)
	offset: int = Field(ge=0)
