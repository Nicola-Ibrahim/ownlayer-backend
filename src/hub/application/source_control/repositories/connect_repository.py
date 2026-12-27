from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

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
from hub.domain.errors import DomainError
from hub.domain.source_control.repository import ConnectedRepository
from shared.mediator import AuthorizationMetadata, Command, command_handler
from shared.mediator.staged import DeferredExecution
from shared.result import Result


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


async def associate_repository(
    connections: SourceControlConnectionRepository,
    repositories: ConnectedRepositoryRepository,
    candidate: ConnectedRepository,
    *,
    allow_existing: bool,
    conflict_message: str,
) -> ConnectedRepository:
    """Revalidate the connector and atomically associate a provider repository."""
    if candidate.project_id is None or candidate.connection_id is None:
        raise HubApplicationError(
            "provider_repository_mismatch",
            "GitHub returned a repository outside the requested scope",
            kind="conflict",
        )
    connection = await connections.get_source_control_connection(
        project_id=candidate.project_id,
        connector_id=candidate.connection_id,
        for_update=True,
    )
    if connection is None:
        raise HubApplicationError(
            "connector_not_found", "GitHub connector was not found", kind="not_found"
        )
    if not connection.connected:
        raise HubApplicationError(
            "connector_disconnected",
            "The GitHub connector was disconnected before repository association",
            kind="unavailable",
        )
    try:
        associated = connection.connect_repository(
            repository_id=candidate.id,
            provider_repository_id=candidate.provider_repository_id,
            slug=candidate.slug.value,
            web_url=candidate.web_url,
            default_branch=candidate.default_branch,
        )
    except DomainError as error:
        raise HubApplicationError(
            "connector_disconnected",
            "The GitHub connector was disconnected before repository association",
            kind="unavailable",
        ) from error

    existing = await repositories.get_repository_by_provider_id(
        project_id=candidate.project_id,
        connector_id=candidate.connection_id,
        provider_repository_id=candidate.provider_repository_id,
    )
    if existing is not None:
        if existing.connected:
            if allow_existing:
                return existing
            raise HubApplicationError(
                "repository_already_connected", conflict_message, kind="conflict"
            )
        associated = existing.reconnect(associated)
    if await repositories.connect_repository(associated):
        return associated
    raced = await repositories.get_repository_by_provider_id(
        project_id=candidate.project_id,
        connector_id=candidate.connection_id,
        provider_repository_id=candidate.provider_repository_id,
    )
    if allow_existing and raced is not None and raced.connected:
        return raced
    raise HubApplicationError("repository_already_connected", conflict_message, kind="conflict")


@command_handler(ConnectRepositoryCommand, staged=True, persists_result=True)
class ConnectRepositoryHandler:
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
        self, command: ConnectRepositoryCommand
    ) -> DeferredExecution[ConnectedRepository]:
        integration, credential = await get_github_connection_access(
            self.connections, project_id=command.project_id, connector_id=command.connector_id
        )
        github_user_id, github_user_login = get_github_authorizing_user(integration)
        provider_id = command.provider_repository_id
        github_repositories = self.github_repositories
        github_authorization = self.github_authorization

        async def invoke() -> ConnectedRepository:
            available = await github_repositories.list_repositories(credential)
            selected = next(
                (item for item in available if item.provider_repository_id == provider_id),
                None,
            )
            if selected is None:
                raise HubApplicationError(
                    "provider_repository_not_found",
                    "GitHub repository was not found",
                    kind="not_found",
                )
            if not await github_authorization.has_repository_write_access(
                credential, selected.slug, github_user_id, github_user_login
            ):
                raise HubApplicationError(
                    "github_repository_access_denied",
                    "The GitHub user who authorized this connection cannot "
                    "write to this repository",
                    kind="forbidden",
                )
            return integration.connect_repository(
                repository_id=uuid4(),
                provider_repository_id=selected.provider_repository_id,
                slug=selected.slug,
                web_url=selected.web_url,
                default_branch=selected.default_branch,
            )

        return invoke

    async def persist(
        self, command: ConnectRepositoryCommand, provider_result: ConnectedRepository
    ) -> Result[ConnectRepositoryResult]:
        if (
            provider_result.project_id != command.project_id
            or provider_result.connection_id != command.connector_id
            or provider_result.provider_repository_id != command.provider_repository_id
        ):
            raise HubApplicationError(
                "provider_repository_mismatch",
                "SourceControlProvider repository result does not match the requested scope",
                kind="conflict",
            )
        provider_result = await associate_repository(
            self.connections,
            self.repositories,
            provider_result,
            allow_existing=False,
            conflict_message="ConnectedRepository is already connected to this project",
        )
        return Result.ok(
            ConnectRepositoryResult(
                id=provider_result.id,
                project_id=provider_result.project_id,
                connector_id=provider_result.connection_id,
                provider=provider_result.provider.value,
                provider_repository_id=provider_result.provider_repository_id,
                slug=provider_result.slug.value,
                web_url=provider_result.web_url,
                default_branch=provider_result.default_branch,
                connected=provider_result.connected,
            )
        )
