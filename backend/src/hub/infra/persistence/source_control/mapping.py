"""Authoritative row reconstruction for source control aggregates."""

from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.domain.source_control.repository import ConnectedRepository, RepositorySlug
from hub.domain.source_control.repository_creation import (
    PrivateRepositoryCreation,
    RepositoryCreationStatus,
)
from hub.domain.source_control.source_import import SourceImport, SourceImportStatus
from hub.infra.persistence.source_control.models import RepositoryRow, SourceControlConnectionRow
from hub.infra.persistence.source_control.operation_models import (
    PrivateRepositoryCreationRow,
    SourceImportRow,
)


def connection_from_row(row: SourceControlConnectionRow) -> SourceControlConnection:
    return SourceControlConnection(
        id=row.id,
        project_id=row.project_id,
        provider=SourceControlProvider(row.provider),
        account_login=row.account_login,
        connected_by=row.connected_by,
        connected=row.connected,
        installation_id=row.installation_id,
        account_id=row.account_id,
        github_user_id=row.github_user_id,
        github_user_login=row.github_user_login,
    )


def repository_from_row(row: RepositoryRow) -> ConnectedRepository:
    return ConnectedRepository(
        id=row.id,
        project_id=row.project_id,
        connection_id=row.connector_id,
        provider=SourceControlProvider(row.provider),
        provider_repository_id=row.provider_repository_id,
        slug=RepositorySlug(row.slug),
        web_url=row.web_url,
        default_branch=row.default_branch,
        connected=row.connected,
    )


def private_repository_creation_from_row(
    row: PrivateRepositoryCreationRow,
) -> PrivateRepositoryCreation:
    return PrivateRepositoryCreation(
        id=row.id,
        project_id=row.project_id,
        connector_id=row.connector_id,
        requested_by=row.requested_by,
        installation_id=row.installation_id,
        account_login=row.account_login,
        github_user_id=row.github_user_id,
        github_user_login=row.github_user_login,
        name=row.name,
        description=row.description,
        status=RepositoryCreationStatus(row.status),
        provider_repository_id=row.provider_repository_id,
        slug=row.slug,
        web_url=row.web_url,
        default_branch=row.default_branch,
        error_code=row.error_code,
    )


def source_import_from_row(row: SourceImportRow) -> SourceImport:
    return SourceImport(
        id=row.id,
        project_id=row.project_id,
        connector_id=row.connector_id,
        requested_by=row.requested_by,
        installation_id=row.installation_id,
        account_login=row.account_login,
        github_user_id=row.github_user_id,
        github_user_login=row.github_user_login,
        archive_sha256=row.archive_sha256,
        repository_name=row.repository_name,
        description=row.description,
        exclude_paths=tuple(row.exclude_paths),
        approved_warning_paths=tuple(row.approved_warning_paths),
        status=SourceImportStatus(row.status),
        repository_id=row.repository_id,
        provider_repository_id=row.provider_repository_id,
        slug=row.slug,
        web_url=row.web_url,
        default_branch=row.default_branch,
        error_code=row.error_code,
    )
