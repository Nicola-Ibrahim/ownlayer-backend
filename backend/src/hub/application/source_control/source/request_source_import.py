"""Validate and durably accept a reviewed source archive for Worker publication."""

import asyncio
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, SecretBytes

from backend_core.mediator import (
    AuthorizationMetadata,
    Command,
    Query,
    command_handler,
    query_handler,
)
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.interfaces.source_control import (
    MAX_SOURCE_ARCHIVE_BYTES,
    MAX_SOURCE_IMPORT_CONTENT_BYTES,
    SourceArchiveInspector,
    SourceControlConnectionRepository,
    SourceImportRepository,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import DomainError
from hub.domain.source_control.connection import SourceControlProvider
from hub.domain.source_control.source_import import SourceImport, SourceImportStatus
from hub.domain.source_control.source_import_review import select_source_import_paths
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from ownlayer_contracts.source_control import (
    import_source,
)


def _archive_too_large() -> HubApplicationError:
    return HubApplicationError(
        "source_archive_too_large",
        "Source archive exceeds the upload size limit",
        kind="response_too_large",
    )


class PublishSourceImportResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    import_id: UUID
    project_id: UUID
    connector_id: UUID
    repository_name: str
    status: SourceImportStatus
    repository_id: UUID | None = None
    provider_repository_id: str | None = None
    slug: str | None = None
    web_url: str | None = None
    default_branch: str | None = None
    error_code: str | None = None


class RequestSourceImportCommand(BaseModel, Command[PublishSourceImportResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.source_import.publish", resource="source_control"
    )

    project_id: UUID
    connector_id: UUID
    archive_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    repository_name: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.-]+$")
    description: str | None = Field(default=None, max_length=200)
    exclude_paths: tuple[str, ...] = Field(default=(), max_length=2_000)
    approved_warning_paths: tuple[str, ...] = Field(default=(), max_length=2_000)
    archive: SecretBytes = Field(repr=False)


class GetSourceImportQuery(BaseModel, Query[PublishSourceImportResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.source_import.get", resource="source_control"
    )

    project_id: UUID
    import_id: UUID


@command_handler(RequestSourceImportCommand)
class RequestSourceImportHandler:
    def __init__(
        self,
        connections: SourceControlConnectionRepository,
        imports: SourceImportRepository,
        outbox: TransactionalOutbox,
        inspector: SourceArchiveInspector,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self._connections = connections
        self._imports = imports
        self._outbox = outbox
        self._inspector = inspector
        self._principal = principal

    async def execute(self, command: RequestSourceImportCommand) -> PublishSourceImportResult:
        connection = await self._connections.get_source_control_connection(
            project_id=command.project_id, connector_id=command.connector_id, for_update=True
        )
        if connection is None or not connection.connected or connection.installation_id is None:
            raise HubApplicationError(
                "connector_disconnected", "Connect GitHub before importing source", kind="conflict"
            )
        if connection.provider is not SourceControlProvider.GITHUB:
            raise HubApplicationError("github_required", "GitHub is required", kind="invalid")
        if connection.github_user_id is None or connection.github_user_login is None:
            raise HubApplicationError(
                "github_user_authorization_required",
                "Authorize the GitHub user who will own the imported repository",
                kind="conflict",
            )
        archive = command.archive.get_secret_value()
        if not archive or len(archive) > MAX_SOURCE_ARCHIVE_BYTES:
            raise _archive_too_large()
        inspection = await asyncio.to_thread(self._inspector.inspect, archive)
        if inspection.sha256 != command.archive_sha256:
            raise HubApplicationError(
                "source_archive_changed",
                "Uploaded source does not match the reviewed archive",
                kind="conflict",
            )
        try:
            paths = select_source_import_paths(
                {item.path: item.warnings for item in inspection.files},
                command.exclude_paths,
                command.approved_warning_paths,
            )
        except DomainError as error:
            raise HubApplicationError(error.code, error.message, kind="invalid") from error
        files = await asyncio.to_thread(self._inspector.read_files, archive, paths)
        if sum(len(item.content) for item in files) > MAX_SOURCE_IMPORT_CONTENT_BYTES:
            raise _archive_too_large()
        source_import = SourceImport(
            id=uuid4(),
            project_id=command.project_id,
            connector_id=command.connector_id,
            requested_by=self._principal.user_id,
            installation_id=connection.installation_id,
            account_login=connection.account_login,
            github_user_id=connection.github_user_id,
            github_user_login=connection.github_user_login,
            archive_sha256=inspection.sha256,
            repository_name=command.repository_name,
            description=command.description,
            exclude_paths=command.exclude_paths,
            approved_warning_paths=command.approved_warning_paths,
        )
        if not await self._imports.add(source_import, archive=archive):
            raise HubApplicationError(
                "source_import_conflict", "Source import could not be staged", kind="conflict"
            )
        await self._outbox.schedule(import_source(source_import.id))
        return PublishSourceImportResult(
            import_id=source_import.id,
            project_id=source_import.project_id,
            connector_id=source_import.connector_id,
            repository_name=source_import.repository_name,
            status=source_import.status,
            repository_id=source_import.repository_id,
            provider_repository_id=source_import.provider_repository_id,
            slug=source_import.slug,
            web_url=source_import.web_url,
            default_branch=source_import.default_branch,
            error_code=source_import.error_code,
        )


@query_handler(GetSourceImportQuery)
class GetSourceImportHandler:
    def __init__(self, imports: SourceImportRepository) -> None:
        self._imports = imports

    async def execute(self, query: GetSourceImportQuery) -> PublishSourceImportResult:
        source_import = await self._imports.get(query.import_id)
        if source_import is None or source_import.project_id != query.project_id:
            raise HubApplicationError(
                "source_import_not_found", "Source import was not found", kind="not_found"
            )
        return PublishSourceImportResult(
            import_id=source_import.id,
            project_id=source_import.project_id,
            connector_id=source_import.connector_id,
            repository_name=source_import.repository_name,
            status=source_import.status,
            repository_id=source_import.repository_id,
            provider_repository_id=source_import.provider_repository_id,
            slug=source_import.slug,
            web_url=source_import.web_url,
            default_branch=source_import.default_branch,
            error_code=source_import.error_code,
        )
