"""Publish a reviewed local source archive into a new private GitHub repository."""

import asyncio
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, SecretBytes

from hub.application.interfaces.source_control import (
    MAX_SOURCE_ARCHIVE_BYTES,
    MAX_SOURCE_IMPORT_CONTENT_BYTES,
    GitHubAuthorizationProvider,
    GitHubRepositoryAccess,
    GitHubRepositoryProvider,
    SourceArchiveInspection,
    SourceArchiveInspector,
)
from hub.application.shared.errors import HubApplicationError
from identity.contracts import AuthenticatedPrincipal
from shared.mediator import AuthorizationMetadata, Command, command_handler


def _select_import_paths(
    inspection: SourceArchiveInspection,
    exclude_paths: tuple[str, ...],
    approved_warning_paths: tuple[str, ...],
) -> frozenset[str]:
    """Apply the reviewed exclusion and warning decisions to inspected archive paths."""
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
    id: UUID
    project_id: UUID
    connector_id: UUID
    provider: str
    provider_repository_id: str
    slug: str
    web_url: str
    default_branch: str
    connected: bool = True


class PublishSourceImportCommand(BaseModel, Command[PublishSourceImportResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="source_control.source_import.publish", resource="source_control"
    )

    project_id: UUID
    connector_id: UUID
    import_id: UUID
    archive_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    repository_name: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.-]+$")
    description: str | None = Field(default=None, max_length=200)
    exclude_paths: tuple[str, ...] = Field(default=(), max_length=2_000)
    approved_warning_paths: tuple[str, ...] = Field(default=(), max_length=2_000)
    archive: SecretBytes = Field(repr=False)


@command_handler(PublishSourceImportCommand, external_io=True)
class PublishSourceImportHandler:
    def __init__(
        self,
        access: GitHubRepositoryAccess,
        github_repositories: GitHubRepositoryProvider,
        github_authorization: GitHubAuthorizationProvider,
        inspector: SourceArchiveInspector,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self._access = access
        self._github_repositories = github_repositories
        self._github_authorization = github_authorization
        self._inspector = inspector
        self._principal = principal

    async def execute(self, command: PublishSourceImportCommand) -> PublishSourceImportResult:
        access = await self._access.get_github_connection_access(
            project_id=command.project_id, connector_id=command.connector_id
        )
        archive = command.archive.get_secret_value()
        if len(archive) > MAX_SOURCE_ARCHIVE_BYTES:
            raise _archive_too_large()
        inspection = await asyncio.to_thread(self._inspector.inspect, archive)
        if inspection.sha256 != command.archive_sha256:
            raise HubApplicationError(
                "source_archive_changed",
                "Uploaded source does not match the reviewed archive",
                kind="conflict",
            )
        paths = _select_import_paths(
            inspection, command.exclude_paths, command.approved_warning_paths
        )
        files = await asyncio.to_thread(self._inspector.read_files, archive, paths)
        if sum(len(item.content) for item in files) > MAX_SOURCE_IMPORT_CONTENT_BYTES:
            raise _archive_too_large()
        provider_repository = await self._github_repositories.import_private_repository(
            access.installation,
            account=access.connection.account_login,
            name=command.repository_name,
            description=command.description,
            import_id=command.import_id,
            archive_sha256=inspection.sha256,
            files=files,
        )
        if not await self._github_authorization.has_repository_write_access(
            access.installation,
            provider_repository.slug,
            access.authorizing_user_id,
            access.authorizing_user_login,
        ):
            raise HubApplicationError(
                "github_repository_access_denied",
                "The GitHub user who authorized this connection cannot write to this repository",
                kind="forbidden",
            )
        candidate = access.connection.connect_repository(
            repository_id=uuid4(),
            provider_repository_id=provider_repository.provider_repository_id,
            slug=provider_repository.slug,
            web_url=provider_repository.web_url,
            default_branch=provider_repository.default_branch,
        )
        created = await self._access.associate_repository(
            candidate,
            principal=self._principal,
            operation=command,
            allow_existing=True,
            conflict_message="Imported repository could not be connected to this project",
        )
        return PublishSourceImportResult(
            import_id=command.import_id,
            id=created.id,
            project_id=created.project_id,
            connector_id=created.connection_id,
            provider=created.provider.value,
            provider_repository_id=created.provider_repository_id,
            slug=created.slug.value,
            web_url=created.web_url,
            default_branch=created.default_branch,
            connected=created.connected,
        )
