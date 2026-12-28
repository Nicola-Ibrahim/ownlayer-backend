"""Persistence for capability-specific GitHub creation and source import requests."""

from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.interfaces.source_control import (
    PrivateRepositoryCreationRepository,
    SourceImportRepository,
)
from hub.domain.source_control.repository_creation import (
    PrivateRepositoryCreation,
    RepositoryCreationStatus,
)
from hub.domain.source_control.source_import import SourceImport, SourceImportStatus
from shared.infra.persistence.hub.source_control.operation_models import (
    PrivateRepositoryCreationRow,
    SourceImportArchiveRow,
    SourceImportRow,
)


class SQLAlchemyPrivateRepositoryCreationRepository(PrivateRepositoryCreationRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, creation_id: UUID) -> PrivateRepositoryCreation | None:
        row = await self._session.scalar(
            select(PrivateRepositoryCreationRow).where(
                PrivateRepositoryCreationRow.id == creation_id
            )
        )
        return None if row is None else _creation(row)

    async def get_active(
        self, *, project_id: UUID, connector_id: UUID, name: str
    ) -> PrivateRepositoryCreation | None:
        row = await self._session.scalar(
            select(PrivateRepositoryCreationRow)
            .where(
                PrivateRepositoryCreationRow.project_id == project_id,
                PrivateRepositoryCreationRow.connector_id == connector_id,
                PrivateRepositoryCreationRow.name == name,
                PrivateRepositoryCreationRow.status == RepositoryCreationStatus.PENDING.value,
            )
            .with_for_update()
        )
        return None if row is None else _creation(row)

    async def get_latest(
        self, *, project_id: UUID, connector_id: UUID, name: str
    ) -> PrivateRepositoryCreation | None:
        row = await self._session.scalar(
            select(PrivateRepositoryCreationRow)
            .where(
                PrivateRepositoryCreationRow.project_id == project_id,
                PrivateRepositoryCreationRow.connector_id == connector_id,
                PrivateRepositoryCreationRow.name == name,
            )
            .order_by(PrivateRepositoryCreationRow.created_at.desc())
            .limit(1)
            .with_for_update()
        )
        return None if row is None else _creation(row)

    async def add(self, creation: PrivateRepositoryCreation) -> bool:
        result = await self._session.execute(
            insert(PrivateRepositoryCreationRow)
            .values(**_creation_values(creation))
            .on_conflict_do_nothing()
            .returning(PrivateRepositoryCreationRow.id)
        )
        return result.scalar_one_or_none() is not None

    async def save(
        self, creation: PrivateRepositoryCreation, *, expected: RepositoryCreationStatus
    ) -> bool:
        result = await self._session.execute(
            update(PrivateRepositoryCreationRow)
            .where(
                PrivateRepositoryCreationRow.id == creation.id,
                PrivateRepositoryCreationRow.status == expected.value,
            )
            .values(**_creation_values(creation))
            .returning(PrivateRepositoryCreationRow.id)
        )
        return result.scalar_one_or_none() is not None


class SQLAlchemySourceImportRepository(SourceImportRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, import_id: UUID) -> SourceImport | None:
        row = await self._session.scalar(
            select(SourceImportRow).where(SourceImportRow.id == import_id)
        )
        return None if row is None else _source_import(row)

    async def get_with_archive(self, import_id: UUID) -> tuple[SourceImport, bytes] | None:
        row = await self._session.scalar(
            select(SourceImportRow).where(SourceImportRow.id == import_id)
        )
        if row is None:
            return None
        archive = await self._session.scalar(
            select(SourceImportArchiveRow.content).where(
                SourceImportArchiveRow.import_id == import_id
            )
        )
        return None if archive is None else (_source_import(row), archive)

    async def add(self, source_import: SourceImport, *, archive: bytes) -> bool:
        result = await self._session.execute(
            insert(SourceImportRow)
            .values(**_source_import_values(source_import), archive_size_bytes=len(archive))
            .on_conflict_do_nothing()
            .returning(SourceImportRow.id)
        )
        if result.scalar_one_or_none() is None:
            return False
        await self._session.execute(
            insert(SourceImportArchiveRow).values(import_id=source_import.id, content=archive)
        )
        return True

    async def save(self, source_import: SourceImport, *, expected: SourceImportStatus) -> bool:
        values = _source_import_values(source_import)
        result = await self._session.execute(
            update(SourceImportRow)
            .where(SourceImportRow.id == source_import.id, SourceImportRow.status == expected.value)
            .values(
                **values,
                completed_at=(
                    func.now() if source_import.status is not SourceImportStatus.PENDING else None
                ),
            )
            .returning(SourceImportRow.id)
        )
        saved = result.scalar_one_or_none() is not None
        if saved and source_import.status is not SourceImportStatus.PENDING:
            await self._session.execute(
                delete(SourceImportArchiveRow).where(
                    SourceImportArchiveRow.import_id == source_import.id
                )
            )
        return saved


def _creation_values(creation: PrivateRepositoryCreation) -> dict[str, object]:
    return {
        "id": creation.id,
        "project_id": creation.project_id,
        "connector_id": creation.connector_id,
        "requested_by": creation.requested_by,
        "installation_id": creation.installation_id,
        "account_login": creation.account_login,
        "github_user_id": creation.github_user_id,
        "github_user_login": creation.github_user_login,
        "name": creation.name,
        "description": creation.description,
        "status": creation.status.value,
        "provider_repository_id": creation.provider_repository_id,
        "slug": creation.slug,
        "web_url": creation.web_url,
        "default_branch": creation.default_branch,
        "error_code": creation.error_code,
    }


def _creation(row: PrivateRepositoryCreationRow) -> PrivateRepositoryCreation:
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


def _source_import_values(source_import: SourceImport) -> dict[str, object]:
    return {
        "id": source_import.id,
        "project_id": source_import.project_id,
        "connector_id": source_import.connector_id,
        "requested_by": source_import.requested_by,
        "installation_id": source_import.installation_id,
        "account_login": source_import.account_login,
        "github_user_id": source_import.github_user_id,
        "github_user_login": source_import.github_user_login,
        "archive_sha256": source_import.archive_sha256,
        "repository_name": source_import.repository_name,
        "description": source_import.description,
        "exclude_paths": list(source_import.exclude_paths),
        "approved_warning_paths": list(source_import.approved_warning_paths),
        "status": source_import.status.value,
        "repository_id": source_import.repository_id,
        "provider_repository_id": source_import.provider_repository_id,
        "slug": source_import.slug,
        "web_url": source_import.web_url,
        "default_branch": source_import.default_branch,
        "error_code": source_import.error_code,
    }


def _source_import(row: SourceImportRow) -> SourceImport:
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
