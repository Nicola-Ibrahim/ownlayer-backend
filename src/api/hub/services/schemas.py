"""HTTP request models for deployable services."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict

from hub.domain.delivery.specification import DeploymentSpecification


class ServiceBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source_repository_id: UUID
    specification: DeploymentSpecification
