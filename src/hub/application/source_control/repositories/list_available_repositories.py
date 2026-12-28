"""List repositories available through an authorized GitHub installation."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.source_control import (
    ConnectedRepositoryRepository,
    GitHubRepository,
    GitHubRepositoryProvider,
    SourceControlConnectionRepository,
)
from hub.application.source_control.connections.connection_access import (
    get_github_authorizing_user,
    get_github_connection_access,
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


@query_handler(ListAvailableRepositoriesQuery)
class ListAvailableRepositoriesHandler:
    def __init__(
        self,
        connections: SourceControlConnectionRepository,
        repositories: ConnectedRepositoryRepository,
        github_repositories: GitHubRepositoryProvider,
    ) -> None:
        self.connections = connections
        self.repositories = repositories
        self.github_repositories = github_repositories

    async def execute(
        self, query: ListAvailableRepositoriesQuery
    ) -> ListAvailableRepositoriesResult:
        connection, installation = await get_github_connection_access(
            self.connections, project_id=query.project_id, connector_id=query.connector_id
        )
        github_user_id, github_user_login = get_github_authorizing_user(connection)
        connected_ids = await self.repositories.connected_provider_repository_ids(
            project_id=query.project_id, connector_id=query.connector_id
        )
        page = await self.github_repositories.list_available_repositories(
            installation,
            github_user_id=github_user_id,
            github_user_login=github_user_login,
            connected_provider_repository_ids=connected_ids,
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
