from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from hub.application.interfaces.source_control import (
    ConnectedRepositoryRepository,
    GitHubAuthorizationProvider,
    GitHubRepositoryProvider,
    SourceControlConnectionRepository,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.connections.connection_access import (
    get_github_authorizing_user,
    get_github_connection_access,
)
from hub.application.source_control.repositories.repository_association import associate_repository
from shared.mediator import AuthorizationMetadata, Command, command_handler


class ConnectRepositoryResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    id: UUID
    project_id: UUID
    connector_id: UUID
    provider: str
    provider_repository_id: str
    slug: str
    web_url: str
    default_branch: str
    connected: bool = True


class ConnectRepositoryCommand(BaseModel, Command[ConnectRepositoryResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.repositories.connect", resource="repository"
    )

    project_id: UUID
    connector_id: UUID
    provider_repository_id: str


@command_handler(ConnectRepositoryCommand)
class ConnectRepositoryHandler:
    def __init__(
        self,
        connections: SourceControlConnectionRepository,
        repositories: ConnectedRepositoryRepository,
        github_repositories: GitHubRepositoryProvider,
        github_authorization: GitHubAuthorizationProvider,
    ) -> None:
        self.connections = connections
        self.repositories = repositories
        self.github_repositories = github_repositories
        self.github_authorization = github_authorization

    async def execute(self, command: ConnectRepositoryCommand) -> ConnectRepositoryResult:
        connection, installation = await get_github_connection_access(
            self.connections, project_id=command.project_id, connector_id=command.connector_id
        )
        github_user_id, github_user_login = get_github_authorizing_user(connection)
        if connection.project_id != command.project_id or connection.id != command.connector_id:
            raise HubApplicationError(
                "provider_repository_mismatch",
                "GitHub connector does not match the requested scope",
                kind="conflict",
            )
        selected = await self.github_repositories.get_repository(
            installation, command.provider_repository_id
        )
        if selected is None:
            raise HubApplicationError(
                "provider_repository_not_found",
                "GitHub repository was not found",
                kind="not_found",
            )
        if not await self.github_authorization.has_repository_write_access(
            installation,
            selected.slug,
            github_user_id,
            github_user_login,
        ):
            raise HubApplicationError(
                "github_repository_access_denied",
                "The GitHub user who authorized this connection cannot write to this repository",
                kind="forbidden",
            )
        candidate = connection.connect_repository(
            repository_id=uuid4(),
            provider_repository_id=selected.provider_repository_id,
            slug=selected.slug,
            web_url=selected.web_url,
            default_branch=selected.default_branch,
        )
        associated = await associate_repository(
            self.connections,
            self.repositories,
            candidate,
            allow_existing=False,
            conflict_message="ConnectedRepository is already connected to this project",
        )
        return ConnectRepositoryResult(
            id=associated.id,
            project_id=associated.project_id,
            connector_id=associated.connection_id,
            provider=associated.provider.value,
            provider_repository_id=associated.provider_repository_id,
            slug=associated.slug.value,
            web_url=associated.web_url,
            default_branch=associated.default_branch,
            connected=associated.connected,
        )
