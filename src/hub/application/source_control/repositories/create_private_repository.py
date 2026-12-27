"""Create and connect a private repository owned by the connector's GitHub account."""

from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.source_control import (
    GitHubAuthorizationProvider,
    GitHubRepositoryAccess,
    GitHubRepositoryProvider,
)
from hub.application.shared.errors import HubApplicationError
from identity.contracts import AuthenticatedPrincipal
from shared.mediator import AuthorizationMetadata, Command, command_handler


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


@command_handler(CreatePrivateRepositoryCommand, external_io=True)
class CreatePrivateRepositoryHandler:
    def __init__(
        self,
        access: GitHubRepositoryAccess,
        github_repositories: GitHubRepositoryProvider,
        github_authorization: GitHubAuthorizationProvider,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self._access = access
        self._github_repositories = github_repositories
        self._github_authorization = github_authorization
        self._principal = principal

    async def execute(
        self, command: CreatePrivateRepositoryCommand
    ) -> CreatePrivateRepositoryResult:
        access = await self._access.get_github_connection_access(
            project_id=command.project_id, connector_id=command.connector_id
        )
        connection = access.connection
        if connection.project_id != command.project_id or connection.id != command.connector_id:
            raise HubApplicationError(
                "provider_repository_mismatch",
                "GitHub connector does not match the requested scope",
                kind="conflict",
            )
        created = await self._github_repositories.create_private_repository(
            access.installation,
            connection.account_login,
            command.name,
            command.description,
        )
        if (
            not created.private
            or created.slug.partition("/")[0].casefold() != connection.account_login.casefold()
        ):
            raise HubApplicationError(
                "provider_repository_mismatch",
                "GitHub returned a repository outside the connected account",
                kind="conflict",
            )
        if not await self._github_authorization.has_repository_write_access(
            access.installation,
            created.slug,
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
            provider_repository_id=created.provider_repository_id,
            slug=created.slug,
            web_url=created.web_url,
            default_branch=created.default_branch,
        )
        associated = await self._access.associate_repository(
            candidate,
            principal=self._principal,
            operation=command,
            allow_existing=True,
            conflict_message="Created GitHub repository is already connected to this project",
        )
        return CreatePrivateRepositoryResult(
            id=associated.id,
            project_id=associated.project_id,
            connector_id=associated.connection_id,
            provider_repository_id=associated.provider_repository_id,
            slug=associated.slug.value,
            web_url=associated.web_url,
            default_branch=associated.default_branch,
        )
