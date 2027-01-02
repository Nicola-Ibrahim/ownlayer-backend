"""List local connected repositories visible to the authenticated user."""

from typing import ClassVar, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.interfaces.source_control import SourceControlQueries
from identity.application.authentication.session_validation import AuthenticatedPrincipal


class ListedRepositoryResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    id: UUID
    project_id: UUID
    connector_id: UUID
    provider: str
    provider_repository_id: str
    slug: str
    web_url: str
    default_branch: str
    connected: bool


class ListRepositoriesResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[ListedRepositoryResult, ...]
    has_more: bool


class ListRepositoriesQuery(BaseModel, Query[ListRepositoriesResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.repositories.list", resource="repository"
    )

    project_id: UUID
    visibility: Literal["all", "assigned"] = "assigned"
    after: UUID | None = None
    limit: int = Field(default=50, ge=1, le=100)


@query_handler(ListRepositoriesQuery)
class ListRepositoriesHandler:
    def __init__(self, repository: SourceControlQueries, principal: AuthenticatedPrincipal) -> None:
        self.repository, self.principal = repository, principal

    async def execute(self, query: ListRepositoriesQuery) -> ListRepositoriesResult:
        result = await self.repository.list_repositories(
            project_id=query.project_id,
            user_id=self.principal.user_id,
            visibility=query.visibility,
            after=query.after,
            limit=query.limit,
        )
        return result
