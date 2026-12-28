"""Validate and durably accept a reviewed source archive for Worker publication."""

import asyncio
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, SecretBytes

from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.interfaces.source_control import (
    MAX_SOURCE_ARCHIVE_BYTES,
    MAX_SOURCE_IMPORT_CONTENT_BYTES,
    SourceArchiveInspection,
    SourceArchiveInspector,
    SourceControlConnectionRepository,
    SourceImportRepository,
)
from hub.application.messages.source_control import SourceImportRequested
from hub.application.shared.errors import HubApplicationError
from hub.domain.source_control.connection import SourceControlProvider
from hub.domain.source_control.source_import import SourceImport, SourceImportStatus
from identity.contracts import AuthenticatedPrincipal
from shared.mediator import AuthorizationMetadata, Command, Query, command_handler, query_handler


def select_source_import_paths(
    inspection: SourceArchiveInspection,
    exclude_paths: tuple[str, ...],
    approved_warning_paths: tuple[str, ...],
) -> frozenset[str]:
    review_files = {item.path: item for item in inspection.files}
    excluded = set(exclude_paths)
    approved = set(approved_warning_paths)
    if len(excluded) != len(exclude_paths) or len(approved) != len(approved_warning_paths):
        raise _invalid_decisions()
    if not excluded <= review_files.keys():
        raise _invalid_decisions()
    warning_paths = {path for path, item in review_files.items() if item.warnings}
    if (
        approved & excluded
        or approved - warning_paths
        or warning_paths != (approved | (warning_paths & excluded))
    ):
        raise _invalid_decisions()
    repository_metadata_paths = {
        path for path, item in review_files.items() if "repository_metadata" in item.warnings
    }
    if not repository_metadata_paths <= excluded:
        raise HubApplicationError(
            "source_import_metadata_excluded",
            "Git repository metadata must be excluded from a source import",
            kind="invalid",
        )
    paths = frozenset(review_files.keys() - excluded)
    if not paths or ".developers-hub/source-import.json" in paths:
        raise _invalid_decisions()
    return paths


def _invalid_decisions() -> HubApplicationError:
    return HubApplicationError(
        "source_import_review_required",
        "Archive exclusions and warning acknowledgements do not match the reviewed file list",
        kind="invalid",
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


class PublishSourceImportCommand(BaseModel, Command[PublishSourceImportResult]):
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


@command_handler(PublishSourceImportCommand)
class PublishSourceImportHandler:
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

    async def execute(self, command: PublishSourceImportCommand) -> PublishSourceImportResult:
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
        paths = select_source_import_paths(
            inspection, command.exclude_paths, command.approved_warning_paths
        )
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
        await self._outbox.schedule(SourceImportRequested(source_import.id))
        return _result(source_import)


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
        return _result(source_import)


def _result(source_import: SourceImport) -> PublishSourceImportResult:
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
