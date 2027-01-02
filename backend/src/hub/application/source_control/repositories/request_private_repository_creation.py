"""Accept durable creation of a private GitHub repository."""

from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import (
    AuthorizationMetadata,
    Command,
    Query,
    command_handler,
    query_handler,
)
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.interfaces.source_control import (
    PrivateRepositoryCreationRepository,
    SourceControlConnectionRepository,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.source_control.connection import SourceControlProvider
from hub.domain.source_control.repository_creation import (
    PrivateRepositoryCreation,
    RepositoryCreationStatus,
)
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from ownlayer_contracts.source_control import (
    create_private_repository,
)


class CreatePrivateRepositoryResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    creation_id: UUID
    project_id: UUID
    connector_id: UUID
    name: str
    status: RepositoryCreationStatus
    provider_repository_id: str | None = None
    slug: str | None = None
    web_url: str | None = None
    default_branch: str | None = None
    error_code: str | None = None


class RequestPrivateRepositoryCreationCommand(BaseModel, Command[CreatePrivateRepositoryResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.repositories.create", resource="source_control"
    )

    project_id: UUID
    connector_id: UUID
    name: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.-]+$")
    description: str | None = Field(default=None, max_length=290)


class GetPrivateRepositoryCreationQuery(BaseModel, Query[CreatePrivateRepositoryResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.repositories.create_status", resource="source_control"
    )

    project_id: UUID
    creation_id: UUID


@command_handler(RequestPrivateRepositoryCreationCommand)
class RequestPrivateRepositoryCreationHandler:
    def __init__(
        self,
        connections: SourceControlConnectionRepository,
        creations: PrivateRepositoryCreationRepository,
        outbox: TransactionalOutbox,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self._connections = connections
        self._creations = creations
        self._outbox = outbox
        self._principal = principal

    async def execute(
        self, command: RequestPrivateRepositoryCreationCommand
    ) -> CreatePrivateRepositoryResult:
        connection = await self._connections.get_source_control_connection(
            project_id=command.project_id, connector_id=command.connector_id, for_update=True
        )
        if connection is None or not connection.connected or connection.installation_id is None:
            raise HubApplicationError(
                "connector_disconnected",
                "Connect GitHub before creating a repository",
                kind="conflict",
            )
        if (
            connection.provider is not SourceControlProvider.GITHUB
            or connection.github_user_id is None
            or connection.github_user_login is None
        ):
            raise HubApplicationError(
                "github_user_authorization_required",
                "Authorize the GitHub user who will own the new repository",
                kind="conflict",
            )
        existing = await self._creations.get_latest(
            project_id=command.project_id,
            connector_id=command.connector_id,
            name=command.name,
        )
        if existing is not None and existing.status is not RepositoryCreationStatus.FAILED:
            if existing.status is RepositoryCreationStatus.PENDING:
                await self._outbox.schedule(create_private_repository(existing.id))
            return CreatePrivateRepositoryResult(
                creation_id=existing.id,
                project_id=existing.project_id,
                connector_id=existing.connector_id,
                name=existing.name,
                status=existing.status,
                provider_repository_id=existing.provider_repository_id,
                slug=existing.slug,
                web_url=existing.web_url,
                default_branch=existing.default_branch,
                error_code=existing.error_code,
            )
        creation = PrivateRepositoryCreation(
            id=uuid4(),
            project_id=command.project_id,
            connector_id=command.connector_id,
            requested_by=self._principal.user_id,
            installation_id=connection.installation_id,
            account_login=connection.account_login,
            github_user_id=connection.github_user_id,
            github_user_login=connection.github_user_login,
            name=command.name,
            description=command.description,
        )
        if not await self._creations.add(creation):
            existing = await self._creations.get_active(
                project_id=command.project_id,
                connector_id=command.connector_id,
                name=command.name,
            )
            if existing is None:
                raise HubApplicationError(
                    "repository_creation_conflict",
                    "Repository creation could not be accepted",
                    kind="conflict",
                )
            creation = existing
        await self._outbox.schedule(create_private_repository(creation.id))
        return CreatePrivateRepositoryResult(
            creation_id=creation.id,
            project_id=creation.project_id,
            connector_id=creation.connector_id,
            name=creation.name,
            status=creation.status,
            provider_repository_id=creation.provider_repository_id,
            slug=creation.slug,
            web_url=creation.web_url,
            default_branch=creation.default_branch,
            error_code=creation.error_code,
        )


@query_handler(GetPrivateRepositoryCreationQuery)
class GetPrivateRepositoryCreationHandler:
    def __init__(self, creations: PrivateRepositoryCreationRepository) -> None:
        self._creations = creations

    async def execute(
        self, query: GetPrivateRepositoryCreationQuery
    ) -> CreatePrivateRepositoryResult:
        creation = await self._creations.get(query.creation_id)
        if creation is None or creation.project_id != query.project_id:
            raise HubApplicationError(
                "repository_creation_not_found",
                "Repository creation was not found",
                kind="not_found",
            )
        return CreatePrivateRepositoryResult(
            creation_id=creation.id,
            project_id=creation.project_id,
            connector_id=creation.connector_id,
            name=creation.name,
            status=creation.status,
            provider_repository_id=creation.provider_repository_id,
            slug=creation.slug,
            web_url=creation.web_url,
            default_branch=creation.default_branch,
            error_code=creation.error_code,
        )
