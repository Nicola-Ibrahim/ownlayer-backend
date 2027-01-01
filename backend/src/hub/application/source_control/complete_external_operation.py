"""Apply versioned Worker observations for accepted GitHub operations."""

from typing import ClassVar
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.source_control import (
    ConnectedRepositoryStore,
    PrivateRepositoryCreationRepository,
    SourceControlConnectionRepository,
    SourceImportRepository,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.domain.source_control.repository import ConnectedRepository, RepositorySlug
from hub.domain.source_control.repository_creation import (
    PrivateRepositoryCreation,
    RepositoryCreationStatus,
)
from hub.domain.source_control.source_import import SourceImport, SourceImportStatus
from ownlayer_contracts.source_control import (
    PrivateRepositoryCreationResultMessage,
    SourceImportResultMessage,
)


class SourceControlResultApplied(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    applied: bool


class CompletePrivateRepositoryCreationCommand(BaseModel, Command[SourceControlResultApplied]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.repository_creation.result", mode="internal"
    )

    message: PrivateRepositoryCreationResultMessage


class CompleteSourceImportCommand(BaseModel, Command[SourceControlResultApplied]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.source_import.result", mode="internal"
    )

    message: SourceImportResultMessage


@command_handler(CompletePrivateRepositoryCreationCommand)
class CompletePrivateRepositoryCreationHandler:
    def __init__(
        self,
        creations: PrivateRepositoryCreationRepository,
        connections: SourceControlConnectionRepository,
        repositories: ConnectedRepositoryStore,
    ) -> None:
        self._creations = creations
        self._connections = connections
        self._repositories = repositories

    async def execute(
        self, command: CompletePrivateRepositoryCreationCommand
    ) -> SourceControlResultApplied:
        message = command.message
        creation = await self._creations.get(message.creation_id)
        if creation is None:
            raise _not_found("repository_creation_not_found", "Repository creation was not found")
        if creation.status is not RepositoryCreationStatus.PENDING:
            if _creation_matches_result(creation, message):
                return SourceControlResultApplied(applied=False)
            raise _conflict("repository_creation_result_conflict", "Result no longer matches")

        if message.outcome == "failed":
            updated = creation.fail(error_code=message.error_code or "provider_failure")
            if not await self._creations.save(updated, expected=RepositoryCreationStatus.PENDING):
                raise _conflict("repository_creation_result_conflict", "Creation changed")
            return SourceControlResultApplied(applied=True)

        connection = await self._connections.get_source_control_connection(
            project_id=creation.project_id, connector_id=creation.connector_id, for_update=True
        )
        if not _authorized_connection(creation, connection):
            updated = creation.fail(error_code="connector_disconnected")
            if not await self._creations.save(updated, expected=RepositoryCreationStatus.PENDING):
                raise _conflict("repository_creation_result_conflict", "Creation changed")
            return SourceControlResultApplied(applied=True)

        candidate = _repository(
            repository_id=uuid5(NAMESPACE_URL, f"developers-hub:repository:{creation.id}"),
            project_id=creation.project_id,
            connector_id=creation.connector_id,
            account_login=creation.account_login,
            provider_repository_id=message.provider_repository_id,
            slug=message.slug,
            web_url=message.web_url,
            default_branch=message.default_branch,
        )
        associated = await self._associate(candidate)
        completed = creation.succeed(
            provider_repository_id=associated.provider_repository_id,
            slug=associated.slug.value,
            web_url=associated.web_url,
            default_branch=associated.default_branch,
        )
        if not await self._creations.save(completed, expected=RepositoryCreationStatus.PENDING):
            raise _conflict("repository_creation_result_conflict", "Creation changed")
        return SourceControlResultApplied(applied=True)

    async def _associate(self, candidate: ConnectedRepository) -> ConnectedRepository:
        existing = await self._repositories.get_repository_by_provider_id(
            project_id=candidate.project_id,
            connector_id=candidate.connection_id,
            provider_repository_id=candidate.provider_repository_id,
        )
        if existing is None:
            if not await self._repositories.connect_repository(candidate):
                raise _conflict("repository_already_connected", "Repository association changed")
            return candidate
        if existing.connected:
            return existing
        reconnected = existing.reconnect(candidate)
        if not await self._repositories.save_repository(reconnected):
            raise _conflict("repository_already_connected", "Repository association changed")
        return reconnected


@command_handler(CompleteSourceImportCommand)
class CompleteSourceImportHandler:
    def __init__(
        self,
        imports: SourceImportRepository,
        connections: SourceControlConnectionRepository,
        repositories: ConnectedRepositoryStore,
    ) -> None:
        self._imports = imports
        self._connections = connections
        self._repositories = repositories

    async def execute(self, command: CompleteSourceImportCommand) -> SourceControlResultApplied:
        message = command.message
        source_import = await self._imports.get(message.import_id)
        if source_import is None:
            raise _not_found("source_import_not_found", "Source import was not found")
        if source_import.status is not SourceImportStatus.PENDING:
            if _import_matches_result(source_import, message):
                return SourceControlResultApplied(applied=False)
            raise _conflict("source_import_result_conflict", "Result no longer matches")

        if message.outcome == "failed":
            failed = source_import.fail(error_code=message.error_code or "provider_failure")
            if not await self._imports.save(failed, expected=SourceImportStatus.PENDING):
                raise _conflict("source_import_result_conflict", "Import changed")
            return SourceControlResultApplied(applied=True)

        connection = await self._connections.get_source_control_connection(
            project_id=source_import.project_id,
            connector_id=source_import.connector_id,
            for_update=True,
        )
        if not _authorized_connection(source_import, connection):
            failed = source_import.fail(error_code="connector_disconnected")
            if not await self._imports.save(failed, expected=SourceImportStatus.PENDING):
                raise _conflict("source_import_result_conflict", "Import changed")
            return SourceControlResultApplied(applied=True)

        repository_id = uuid5(
            NAMESPACE_URL, f"developers-hub:source-import-repository:{source_import.id}"
        )
        candidate = _repository(
            repository_id=repository_id,
            project_id=source_import.project_id,
            connector_id=source_import.connector_id,
            account_login=source_import.account_login,
            provider_repository_id=message.provider_repository_id,
            slug=message.slug,
            web_url=message.web_url,
            default_branch=message.default_branch,
        )
        associated = await self._associate(candidate)
        completed = source_import.succeed(
            repository_id=associated.id,
            provider_repository_id=associated.provider_repository_id,
            slug=associated.slug.value,
            web_url=associated.web_url,
            default_branch=associated.default_branch,
        )
        if not await self._imports.save(completed, expected=SourceImportStatus.PENDING):
            raise _conflict("source_import_result_conflict", "Import changed")
        return SourceControlResultApplied(applied=True)

    async def _associate(self, candidate: ConnectedRepository) -> ConnectedRepository:
        existing = await self._repositories.get_repository_by_provider_id(
            project_id=candidate.project_id,
            connector_id=candidate.connection_id,
            provider_repository_id=candidate.provider_repository_id,
        )
        if existing is None:
            if not await self._repositories.connect_repository(candidate):
                raise _conflict("repository_already_connected", "Repository association changed")
            return candidate
        if existing.connected:
            return existing
        reconnected = existing.reconnect(candidate)
        if not await self._repositories.save_repository(reconnected):
            raise _conflict("repository_already_connected", "Repository association changed")
        return reconnected


def _repository(
    *,
    repository_id: UUID,
    project_id: UUID,
    connector_id: UUID,
    account_login: str,
    provider_repository_id: str | None,
    slug: str | None,
    web_url: str | None,
    default_branch: str | None,
) -> ConnectedRepository:
    if not all((provider_repository_id, slug, web_url, default_branch)):
        raise _conflict("provider_result_incomplete", "Provider result is incomplete")
    assert provider_repository_id is not None
    assert slug is not None
    assert web_url is not None
    assert default_branch is not None
    if slug.partition("/")[0].casefold() != account_login.casefold():
        raise _conflict("provider_repository_mismatch", "Repository owner changed")
    return ConnectedRepository(
        repository_id,
        project_id,
        connector_id,
        SourceControlProvider.GITHUB,
        provider_repository_id,
        RepositorySlug(slug),
        web_url,
        default_branch,
    )


def _authorized_connection(
    operation: PrivateRepositoryCreation | SourceImport,
    connection: SourceControlConnection | None,
) -> bool:
    return bool(
        connection is not None
        and connection.connected
        and connection.provider is SourceControlProvider.GITHUB
        and connection.installation_id == operation.installation_id
        and connection.account_login.casefold() == operation.account_login.casefold()
        and connection.github_user_id == operation.github_user_id
        and connection.github_user_login == operation.github_user_login
    )


def _creation_matches_result(
    creation: PrivateRepositoryCreation,
    message: PrivateRepositoryCreationResultMessage,
) -> bool:
    if message.outcome == "succeeded":
        return bool(
            creation.status is RepositoryCreationStatus.SUCCEEDED
            and creation.provider_repository_id == message.provider_repository_id
            and creation.slug == message.slug
            and creation.web_url == message.web_url
            and creation.default_branch == message.default_branch
        )
    return bool(
        creation.status is RepositoryCreationStatus.FAILED
        and creation.error_code == message.error_code
    )


def _import_matches_result(source_import: SourceImport, message: SourceImportResultMessage) -> bool:
    if message.outcome == "succeeded":
        return bool(
            source_import.status is SourceImportStatus.SUCCEEDED
            and source_import.provider_repository_id == message.provider_repository_id
            and source_import.slug == message.slug
            and source_import.web_url == message.web_url
            and source_import.default_branch == message.default_branch
        )
    return bool(
        source_import.status is SourceImportStatus.FAILED
        and source_import.error_code == message.error_code
    )


def _not_found(code: str, message: str) -> HubApplicationError:
    return HubApplicationError(code, message, kind="not_found")


def _conflict(code: str, message: str) -> HubApplicationError:
    return HubApplicationError(code, message, kind="conflict")
