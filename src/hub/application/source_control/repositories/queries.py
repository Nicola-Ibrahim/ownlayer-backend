"""Project-scoped source-control and connected-repository queries."""

import asyncio
from typing import ClassVar, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.source_control import (
    ConnectedRepositoryRepository,
    GitHubInstallation,
    GitHubRepository,
    GitHubRepositoryAuthorizationProvider,
    GitHubRepositoryProvider,
    GitHubRepositoryReader,
    RepositoryProviderAccess,
    SourceControlConnectionRepository,
    SourceControlQueries,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.connections.connection_access import (
    get_github_authorizing_user,
    get_github_connection_access,
)
from identity.contracts import AuthenticatedPrincipal
from shared.mediator import AuthorizationMetadata, Query, query_handler
from shared.mediator.staged import DeferredExecution


async def get_repository_provider_access(
    queries: SourceControlQueries, *, project_id: UUID, repository_id: UUID
) -> RepositoryProviderAccess:
    context = await queries.get_repository_provider_context(
        project_id=project_id, repository_id=repository_id
    )
    if context is None:
        raise HubApplicationError(
            "repository_not_found", "Connected repository was not found", kind="not_found"
        )
    if not context.repository_connected:
        raise HubApplicationError(
            "repository_disconnected",
            "The connected repository is disconnected",
            kind="unavailable",
        )
    if context.connector_connected is None:
        raise HubApplicationError(
            "connector_not_found", "GitHub connector was not found", kind="not_found"
        )
    if not context.connector_connected:
        raise HubApplicationError(
            "connector_disconnected", "The GitHub connector is disconnected", kind="unavailable"
        )
    if context.installation_id is None:
        raise HubApplicationError(
            "connector_credential_unavailable",
            "The GitHub connector credential is unavailable",
            kind="unavailable",
        )
    return RepositoryProviderAccess(
        context.repository_slug, GitHubInstallation(context.installation_id)
    )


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


@query_handler(ListAvailableRepositoriesQuery, staged=True)
class ListAvailableRepositoriesHandler:
    def __init__(
        self,
        connections: SourceControlConnectionRepository,
        repositories: ConnectedRepositoryRepository,
        github_repositories: GitHubRepositoryProvider,
        github_authorization: GitHubRepositoryAuthorizationProvider,
    ) -> None:
        self.connections = connections
        self.repositories = repositories
        self.github_repositories = github_repositories
        self.github_authorization = github_authorization

    async def prepare(
        self, query: ListAvailableRepositoriesQuery
    ) -> DeferredExecution[ListAvailableRepositoriesResult]:
        integration, credential = await get_github_connection_access(
            self.connections, project_id=query.project_id, connector_id=query.connector_id
        )
        github_user_id, github_user_login = get_github_authorizing_user(integration)
        connected_ids = await self.repositories.connected_provider_repository_ids(
            project_id=query.project_id, connector_id=query.connector_id
        )
        github_repositories = self.github_repositories
        github_authorization = self.github_authorization
        result_mapper = self._result

        async def invoke() -> ListAvailableRepositoriesResult:
            available: list[AvailableRepositoryResult] = []
            provider_offset = query.offset
            next_offset: int | None = None
            exhausted = False
            while len(available) <= query.limit:
                provider_page = await github_repositories.list_repositories(
                    credential, offset=provider_offset, limit=100
                )
                if not provider_page:
                    exhausted = True
                    break
                indexed_candidates = tuple(
                    (provider_offset + index, repository)
                    for index, repository in enumerate(provider_page)
                    if repository.provider_repository_id not in connected_ids
                )
                provider_offset += len(provider_page)
                for start in range(0, len(indexed_candidates), 8):
                    batch = indexed_candidates[start : start + 8]
                    permissions = await asyncio.gather(
                        *(
                            github_authorization.has_repository_write_access(
                                credential,
                                repository.slug,
                                github_user_id,
                                github_user_login,
                            )
                            for _, repository in batch
                        )
                    )
                    for (repository_offset, repository), has_write_access in zip(
                        batch, permissions, strict=True
                    ):
                        if has_write_access:
                            available.append(result_mapper(repository))
                            if len(available) > query.limit:
                                next_offset = repository_offset
                                break
                    if next_offset is not None:
                        break
                if next_offset is not None:
                    break
                if len(provider_page) < 100:
                    exhausted = True
                    break
            return ListAvailableRepositoriesResult(
                items=tuple(available[: query.limit]),
                has_more=next_offset is not None and not exhausted,
                next_offset=next_offset,
            )

        return invoke

    @staticmethod
    def _result(repository: GitHubRepository) -> AvailableRepositoryResult:
        return AvailableRepositoryResult(
            provider_repository_id=repository.provider_repository_id,
            slug=repository.slug,
            web_url=repository.web_url,
            default_branch=repository.default_branch,
            private=repository.private,
        )


class GetRepositoryResult(BaseModel):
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


class GetRepositoryQuery(BaseModel, Query[GetRepositoryResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.repositories.get", resource="repository"
    )

    project_id: UUID
    repository_id: UUID


@query_handler(GetRepositoryQuery)
class GetRepositoryHandler:
    def __init__(self, repository: SourceControlQueries) -> None:
        self.repository = repository

    async def execute(self, query: GetRepositoryQuery) -> GetRepositoryResult:
        repository = await self.repository.get_repository(
            project_id=query.project_id,
            repository_id=query.repository_id,
        )
        if repository is None:
            raise HubApplicationError(
                "repository_not_found", "Connected repository was not found", kind="not_found"
            )
        return repository


class ListRepositoriesResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[GetRepositoryResult, ...]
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
        return await self.repository.list_repositories(
            project_id=query.project_id,
            user_id=self.principal.user_id,
            visibility=query.visibility,
            after=query.after,
            limit=query.limit,
        )


class RepositoryMemberResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    user_id: UUID
    role: str


class ListRepositoryMembersResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[RepositoryMemberResult, ...]
    has_more: bool


class ListRepositoryMembersQuery(BaseModel, Query[ListRepositoryMembersResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.repository_access.list", resource="repository"
    )

    project_id: UUID
    repository_id: UUID
    after: UUID | None = None
    limit: int = Field(default=50, ge=1, le=100)


@query_handler(ListRepositoryMembersQuery)
class ListRepositoryMembersHandler:
    def __init__(self, repository: SourceControlQueries) -> None:
        self.repository = repository

    async def execute(self, query: ListRepositoryMembersQuery) -> ListRepositoryMembersResult:
        result = await self.repository.list_repository_members(
            project_id=query.project_id,
            repository_id=query.repository_id,
            after=query.after,
            limit=query.limit,
        )
        if result is None:
            raise HubApplicationError(
                "repository_not_found", "Connected repository was not found", kind="not_found"
            )
        return result


class BranchResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    name: str
    commit_sha: str


class ListBranchesResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[BranchResult, ...]
    has_more: bool


class ListBranchesQuery(BaseModel, Query[ListBranchesResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.branches.list", resource="repository"
    )

    project_id: UUID
    repository_id: UUID
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=100)


@query_handler(ListBranchesQuery, staged=True)
class ListBranchesHandler:
    def __init__(self, integrations: SourceControlQueries, github: GitHubRepositoryReader) -> None:
        self.integrations, self.github = integrations, github

    async def prepare(self, query: ListBranchesQuery) -> DeferredExecution[ListBranchesResult]:
        access = await get_repository_provider_access(
            self.integrations, project_id=query.project_id, repository_id=query.repository_id
        )
        github = self.github

        async def invoke() -> ListBranchesResult:
            branches = await github.list_branches(
                access.installation,
                access.slug,
                offset=query.offset,
                limit=query.limit + 1,
            )
            return ListBranchesResult(
                items=tuple(
                    BranchResult(name=branch.name, commit_sha=branch.commit_sha)
                    for branch in branches[: query.limit]
                ),
                has_more=len(branches) > query.limit,
            )

        return invoke
