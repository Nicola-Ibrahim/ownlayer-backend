"""Create and connect a private repository owned by the connector's GitHub account."""

from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.source_control import (
    ConnectedRepositoryRepository,
    GitHubRepositoryAuthorizationProvider,
    GitHubRepositoryProvider,
    SourceControlConnectionRepository,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.connections.connection_access import (
    get_github_authorizing_user,
    get_github_connection_access,
)
from hub.application.source_control.repositories.connect_repository import associate_repository
from hub.domain.source_control.repository import ConnectedRepository
from shared.mediator import AuthorizationMetadata, Command, command_handler
from shared.mediator.staged import DeferredExecution
from shared.result import Result


class CreatePrivateRepositoryResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    id: UUID
    project_id: UUID
    connector_id: UUID
    provider_repository_id: str
    slug: str
    web_url: str
    default_branch: str
    connected: bool = True


class CreatePrivateRepositoryCommand(BaseModel, Command[CreatePrivateRepositoryResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.repositories.create", resource="source_control"
    )

    project_id: UUID
    connector_id: UUID
    name: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.-]+$")
    description: str | None = Field(default=None, max_length=350)


@command_handler(CreatePrivateRepositoryCommand, staged=True, persists_result=True)
class CreatePrivateRepositoryHandler:
    def __init__(
        self,
        connections: SourceControlConnectionRepository,
        repositories: ConnectedRepositoryRepository,
        github_repositories: GitHubRepositoryProvider,
        github_authorization: GitHubRepositoryAuthorizationProvider,
    ) -> None:
        self._connections = connections
        self._repositories = repositories
        self._github_repositories = github_repositories
        self._github_authorization = github_authorization

    async def prepare(
        self, command: CreatePrivateRepositoryCommand
    ) -> DeferredExecution[ConnectedRepository]:
        integration, credential = await get_github_connection_access(
            self._connections, project_id=command.project_id, connector_id=command.connector_id
        )
        github_user_id, github_user_login = get_github_authorizing_user(integration)
        github_repositories = self._github_repositories
        github_authorization = self._github_authorization

        account = integration.account_login
        name = command.name
        description = command.description

        async def create_private_repository() -> ConnectedRepository:
            created = await github_repositories.create_private_repository(
                credential, account, name, description
            )
            if not await github_authorization.has_repository_write_access(
                credential, created.slug, github_user_id, github_user_login
            ):
                raise HubApplicationError(
                    "github_repository_access_denied",
                    "The GitHub user who authorized this connection cannot "
                    "write to this repository",
                    kind="forbidden",
                )
            return integration.connect_repository(
                repository_id=uuid4(),
                provider_repository_id=created.provider_repository_id,
                slug=created.slug,
                web_url=created.web_url,
                default_branch=created.default_branch,
            )

        return create_private_repository

    async def persist(
        self, command: CreatePrivateRepositoryCommand, created: ConnectedRepository
    ) -> Result[CreatePrivateRepositoryResult]:
        if (
            created.project_id != command.project_id
            or created.connection_id != command.connector_id
        ):
            raise HubApplicationError(
                "provider_repository_mismatch",
                "GitHub returned a repository outside the requested scope",
                kind="conflict",
            )
        created = await associate_repository(
            self._connections,
            self._repositories,
            created,
            allow_existing=True,
            conflict_message="Created GitHub repository is already connected to this project",
        )
        return Result.ok(
            CreatePrivateRepositoryResult(
                id=created.id,
                project_id=created.project_id,
                connector_id=created.connection_id,
                provider_repository_id=created.provider_repository_id,
                slug=created.slug.value,
                web_url=created.web_url,
                default_branch=created.default_branch,
            )
        )
