"""HTTP request models for project hosting setup."""

from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class SelectHostingBlueprintBody(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    blueprint_id: str = Field(min_length=1, max_length=100)
    blueprint_version: str = Field(min_length=1, max_length=32)
    service_id: UUID
    source_preparation_id: UUID
    development_environment_id: UUID
    production_environment_id: UUID
    development_server_id: UUID
    production_server_id: UUID
    development_domain: str = Field(min_length=1, max_length=253)
    production_domain: str = Field(min_length=1, max_length=253)


class ConfigureDeploymentEnvironmentsBody(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    production_reviewer_ids: tuple[Annotated[int, Field(gt=0)], ...] = Field(
        min_length=1, max_length=6
    )
