"""List the versioned hosting blueprints available to a project member."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.domain.hosting.blueprint import FASTAPI_VPS_POSTGRESQL_V1_2


class HostingBlueprintResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    id: str
    version: str
    name: str
    description: str


class ListHostingBlueprintsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[HostingBlueprintResult, ...]


class ListHostingBlueprintsQuery(BaseModel, Query[ListHostingBlueprintsResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="onboarding.blueprints.list", resource="project_onboarding"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID


@query_handler(ListHostingBlueprintsQuery)
class ListHostingBlueprintsHandler:
    async def execute(self, query: ListHostingBlueprintsQuery) -> ListHostingBlueprintsResult:
        del query
        blueprint = FASTAPI_VPS_POSTGRESQL_V1_2
        return ListHostingBlueprintsResult(
            items=(
                HostingBlueprintResult(
                    id=blueprint.id,
                    version=blueprint.version,
                    name=blueprint.name,
                    description=blueprint.description,
                ),
            )
        )
