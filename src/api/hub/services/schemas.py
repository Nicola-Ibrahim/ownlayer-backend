"""HTTP request models for deployable services."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict

from hub.application.services.create_service import ServiceResult
from hub.domain.delivery.specification import DeploymentSpecification


class ServiceBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source_repository_id: UUID
    specification: DeploymentSpecification


class ServicePage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[ServiceResult]
    next_cursor: str | None
