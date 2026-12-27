"""List repositories available through an authorized GitHub installation."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.source_control import (
    GitHubRepository,
    GitHubRepositoryAccess,
    GitHubRepositoryProvider,
)
from shared.mediator import AuthorizationMetadata, Query, query_handler


class AvailableRepositoryResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    provider_repository_id: str
    slug: str
    web_url: str
    default_branch: str
    private: bool


class ListAvailableRepositoriesResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[AvailableRepositoryResult, ...]
    has_more: bool
    next_offset: int | None


class ListAvailableRepositoriesQuery(BaseModel, Query[ListAvailableRepositoriesResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.repositories.available.list", resource="repository"
    )

    project_id: UUID
    connector_id: UUID
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=100)


@query_handler(ListAvailableRepositoriesQuery, external_io=True)
class ListAvailableRepositoriesHandler:
    def __init__(
        self,
        access: GitHubRepositoryAccess,
        github_repositories: GitHubRepositoryProvider,
    ) -> None:
        self.access = access
        self.github_repositories = github_repositories

    async def execute(
        self, query: ListAvailableRepositoriesQuery
    ) -> ListAvailableRepositoriesResult:
        access = await self.access.get_available_repositories_access(
            project_id=query.project_id, connector_id=query.connector_id
        )
        page = await self.github_repositories.list_available_repositories(
            access.installation,
            github_user_id=access.github_user_id,
            github_user_login=access.github_user_login,
            connected_provider_repository_ids=access.connected_provider_repository_ids,
            offset=query.offset,
            limit=query.limit,
        )
        return ListAvailableRepositoriesResult(
            items=tuple(self._result(repository) for repository in page.repositories),
            has_more=page.has_more,
            next_offset=page.next_offset,
        )

    @staticmethod
    def _result(repository: GitHubRepository) -> AvailableRepositoryResult:
        return AvailableRepositoryResult(
            provider_repository_id=repository.provider_repository_id,
            slug=repository.slug,
            web_url=repository.web_url,
            default_branch=repository.default_branch,
            private=repository.private,
        )
