"""Authorize narrowly scoped Worker inputs for accepted source-control operations."""

from base64 import b64encode
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.source_control import (
    ConnectedRepositoryStore,
    PrivateRepositoryCreationRepository,
    SourceControlConnectionRepository,
    SourceImportRepository,
)
from hub.application.interfaces.source_preparation import SourcePreparationRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.domain.source_control.repository_creation import PrivateRepositoryCreation
from hub.domain.source_control.source_import import SourceImport
from hub.domain.source_control.source_import_review import select_source_import_paths
from ownlayer_contracts.source_control import (
    PrivateRepositoryCreationExecutionContext,
    SourceImportExecutionContext,
    SourceImportReviewRequest,
    SourceImportReviewResult,
    SourcePreparationExecutionContext,
    SourcePreparationExecutionRequest,
)


class GetPrivateRepositoryCreationContextCommand(
    BaseModel, Command[PrivateRepositoryCreationExecutionContext]
):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.repository_creation.context", mode="internal"
    )

    creation_id: UUID


class GetSourceImportContextCommand(BaseModel, Command[SourceImportExecutionContext]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.source_import.context", mode="internal"
    )

    import_id: UUID


class ReviewSourceImportFilesCommand(BaseModel, Command[SourceImportReviewResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.source_import.context", mode="internal"
    )

    request: SourceImportReviewRequest


class GetSourcePreparationContextCommand(BaseModel, Command[SourcePreparationExecutionContext]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.source_preparation.context", mode="internal"
    )

    request: SourcePreparationExecutionRequest


@command_handler(GetPrivateRepositoryCreationContextCommand)
class GetPrivateRepositoryCreationContextHandler:
    def __init__(
        self,
        creations: PrivateRepositoryCreationRepository,
        connections: SourceControlConnectionRepository,
    ) -> None:
        self._creations = creations
        self._connections = connections

    async def execute(
        self, command: GetPrivateRepositoryCreationContextCommand
    ) -> PrivateRepositoryCreationExecutionContext:
        creation = await self._creations.get(command.creation_id)
        if creation is None or creation.status.value != "pending":
            raise _unavailable()
        connection = await self._connections.get_source_control_connection(
            project_id=creation.project_id, connector_id=creation.connector_id
        )
        if not _authorized(creation, connection):
            raise _unavailable()
        return PrivateRepositoryCreationExecutionContext(
            creation_id=creation.id,
            project_id=creation.project_id,
            connector_id=creation.connector_id,
            installation_id=creation.installation_id,
            account_login=creation.account_login,
            github_user_id=creation.github_user_id,
            github_user_login=creation.github_user_login,
            name=creation.name,
            description=creation.description,
        )


@command_handler(GetSourceImportContextCommand)
class GetSourceImportContextHandler:
    def __init__(
        self,
        imports: SourceImportRepository,
        connections: SourceControlConnectionRepository,
    ) -> None:
        self._imports = imports
        self._connections = connections

    async def execute(self, command: GetSourceImportContextCommand) -> SourceImportExecutionContext:
        loaded = await self._imports.get_with_archive(command.import_id)
        if loaded is None:
            raise _unavailable()
        source_import, archive = loaded
        if source_import.status.value != "pending":
            raise _unavailable()
        connection = await self._connections.get_source_control_connection(
            project_id=source_import.project_id, connector_id=source_import.connector_id
        )
        if not _authorized(source_import, connection):
            raise _unavailable()
        return SourceImportExecutionContext(
            import_id=source_import.id,
            project_id=source_import.project_id,
            connector_id=source_import.connector_id,
            installation_id=source_import.installation_id,
            account_login=source_import.account_login,
            github_user_id=source_import.github_user_id,
            github_user_login=source_import.github_user_login,
            archive_sha256=source_import.archive_sha256,
            repository_name=source_import.repository_name,
            description=source_import.description,
            archive=b64encode(archive),
        )


@command_handler(ReviewSourceImportFilesCommand)
class ReviewSourceImportFilesHandler:
    def __init__(self, imports: SourceImportRepository) -> None:
        self._imports = imports

    async def execute(self, command: ReviewSourceImportFilesCommand) -> SourceImportReviewResult:
        source_import = await self._imports.get(command.request.import_id)
        if (
            source_import is None
            or source_import.status.value != "pending"
            or source_import.archive_sha256 != command.request.archive_sha256
        ):
            raise _unavailable()
        paths = select_source_import_paths(
            {item.path: item.warnings for item in command.request.files},
            source_import.exclude_paths,
            source_import.approved_warning_paths,
        )
        return SourceImportReviewResult(paths=tuple(sorted(paths)))


@command_handler(GetSourcePreparationContextCommand)
class GetSourcePreparationContextHandler:
    def __init__(
        self,
        preparations: SourcePreparationRepository,
        repositories: ConnectedRepositoryStore,
        connections: SourceControlConnectionRepository,
    ) -> None:
        self._preparations = preparations
        self._repositories = repositories
        self._connections = connections

    async def execute(
        self, command: GetSourcePreparationContextCommand
    ) -> SourcePreparationExecutionContext:
        request = command.request
        preparation = await self._preparations.get(
            project_id=request.project_id, preparation_id=request.preparation_id
        )
        if (
            preparation is None
            or preparation.generation != request.generation
            or preparation.status.value != "pending"
        ):
            raise _unavailable()
        now = await self._preparations.current_time()
        if preparation.next_attempt_at > now or preparation.deadline_at <= now:
            raise _unavailable()
        repository = await self._repositories.get_repository_state(
            project_id=preparation.project_id, repository_id=preparation.repository_id
        )
        if (
            repository is None
            or not repository.connected
            or repository.provider is not SourceControlProvider.GITHUB
        ):
            raise _unavailable()
        connection = await self._connections.get_source_control_connection(
            project_id=repository.project_id, connector_id=repository.connection_id
        )
        if not _authorized_installation(connection, preparation.project_id):
            raise _unavailable()
        assert connection is not None and connection.installation_id is not None
        return SourcePreparationExecutionContext(
            preparation_id=preparation.id,
            generation=preparation.generation,
            project_id=preparation.project_id,
            repository_id=preparation.repository_id,
            installation_id=connection.installation_id,
            repository_slug=repository.slug.value,
            requested_ref=preparation.requested_ref,
            application_module=preparation.application_module,
            dependency_manifest_path=preparation.dependency_manifest_path,
        )


def _authorized(
    operation: PrivateRepositoryCreation | SourceImport,
    connection: SourceControlConnection | None,
) -> bool:
    return bool(
        connection is not None
        and _authorized_installation(connection, operation.project_id)
        and connection.installation_id == operation.installation_id
        and connection.account_login.casefold() == operation.account_login.casefold()
        and connection.github_user_id == operation.github_user_id
        and connection.github_user_login == operation.github_user_login
    )


def _authorized_installation(connection: SourceControlConnection | None, project_id: UUID) -> bool:
    return bool(
        connection is not None
        and connection.project_id == project_id
        and connection.connected
        and connection.provider is SourceControlProvider.GITHUB
        and connection.installation_id is not None
    )


def _unavailable() -> HubApplicationError:
    return HubApplicationError(
        "source_control_execution_unavailable",
        "Authorized source-control execution context is unavailable",
        kind="conflict",
    )
