from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from hub.application.interfaces.source_control import (
    GitHubAuthorizationProvider,
    GitHubRepositoryAccess,
    GitHubRepositoryProvider,
)
from hub.application.shared.errors import HubApplicationError
from identity.contracts import AuthenticatedPrincipal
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


@command_handler(ConnectRepositoryCommand, external_io=True)
class ConnectRepositoryHandler:
    def __init__(
        self,
        access: GitHubRepositoryAccess,
        github_repositories: GitHubRepositoryProvider,
        github_authorization: GitHubAuthorizationProvider,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self.access = access
        self.github_repositories = github_repositories
        self.github_authorization = github_authorization
        self.principal = principal

    async def execute(self, command: ConnectRepositoryCommand) -> ConnectRepositoryResult:
        access = await self.access.get_github_connection_access(
            project_id=command.project_id, connector_id=command.connector_id
        )
        connection = access.connection
        if connection.project_id != command.project_id or connection.id != command.connector_id:
            raise HubApplicationError(
                "provider_repository_mismatch",
                "GitHub connector does not match the requested scope",
                kind="conflict",
            )
        selected = await self.github_repositories.get_repository(
            access.installation, command.provider_repository_id
        )
        if selected is None:
            raise HubApplicationError(
                "provider_repository_not_found",
                "GitHub repository was not found",
                kind="not_found",
            )
        if not await self.github_authorization.has_repository_write_access(
            access.installation,
            selected.slug,
            access.authorizing_user_id,
            access.authorizing_user_login,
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
        associated = await self.access.associate_repository(
            candidate,
            principal=self.principal,
            operation=command,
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
