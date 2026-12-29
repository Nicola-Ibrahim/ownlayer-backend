"""Short, atomic persistence phases for external GitHub source operations."""

from typing import cast
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from hub.domain.errors import DomainError
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.domain.source_control.repository import ConnectedRepository, RepositorySlug
from hub.domain.source_control.repository_creation import (
    PrivateRepositoryCreation,
    RepositoryCreationStatus,
)
from hub.domain.source_control.source_import import SourceImport, SourceImportStatus
from shared.infra.persistence.hub.source_control.models import (
    RepositoryRow,
    SourceControlConnectionRow,
)
from shared.infra.persistence.hub.source_control.operation_models import (
    PrivateRepositoryCreationRow,
    SourceImportArchiveRow,
    SourceImportRow,
)
from worker.errors import WorkerFailure
from worker.jobs.source_control.contracts import (
    ExternalSourceOperationExecution,
    PrivateRepositoryCreationContext,
    SourceImportContext,
)


class SQLAlchemyExternalSourceOperationExecution(ExternalSourceOperationExecution):
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def load_creation(self, creation_id: UUID) -> PrivateRepositoryCreationContext | None:
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(PrivateRepositoryCreationRow).where(
                    PrivateRepositoryCreationRow.id == creation_id
                )
            )
            if row is None:
                return None
            operation = _creation(row)
            connection = await self._connection(
                session, operation.project_id, operation.connector_id
            )
            return PrivateRepositoryCreationContext(operation, connection)

    async def complete_creation(
        self,
        *,
        expected: PrivateRepositoryCreation,
        completed: PrivateRepositoryCreation,
        candidate: ConnectedRepository,
    ) -> bool:
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(PrivateRepositoryCreationRow)
                .where(PrivateRepositoryCreationRow.id == expected.id)
                .with_for_update()
            )
            if row is None or row.status != RepositoryCreationStatus.PENDING.value:
                return False
            current = _creation(row)
            connection_row = await self._connection_row(
                session, current.project_id, current.connector_id, for_update=True
            )
            connection = None if connection_row is None else _connection(connection_row)
            if not _same_connection(current, connection):
                failed = current.fail(error_code="connector_disconnected")
                await session.execute(
                    update(PrivateRepositoryCreationRow)
                    .where(
                        PrivateRepositoryCreationRow.id == current.id,
                        PrivateRepositoryCreationRow.status
                        == RepositoryCreationStatus.PENDING.value,
                    )
                    .values(status=failed.status.value, error_code=failed.error_code)
                )
                return True
            await self._associate(session, candidate, connection)
            await session.execute(
                update(PrivateRepositoryCreationRow)
                .where(
                    PrivateRepositoryCreationRow.id == current.id,
                    PrivateRepositoryCreationRow.status == RepositoryCreationStatus.PENDING.value,
                )
                .values(
                    status=completed.status.value,
                    provider_repository_id=completed.provider_repository_id,
                    slug=completed.slug,
                    web_url=completed.web_url,
                    default_branch=completed.default_branch,
                    error_code=completed.error_code,
                )
            )
            return True

    async def fail_creation(
        self, *, expected: PrivateRepositoryCreation, failed: PrivateRepositoryCreation
    ) -> bool:
        async with self._sessions() as session, session.begin():
            result = await session.execute(
                update(PrivateRepositoryCreationRow)
                .where(
                    PrivateRepositoryCreationRow.id == expected.id,
                    PrivateRepositoryCreationRow.status == RepositoryCreationStatus.PENDING.value,
                )
                .values(status=failed.status.value, error_code=failed.error_code)
            )
            return bool(result.rowcount == 1)  # type: ignore[attr-defined]

    async def load_import(self, import_id: UUID) -> SourceImportContext | None:
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(SourceImportRow).where(SourceImportRow.id == import_id)
            )
            if row is None:
                return None
            archive = await session.scalar(
                select(SourceImportArchiveRow.content).where(
                    SourceImportArchiveRow.import_id == import_id
                )
            )
            if archive is None:
                return None
            operation = _source_import(row)
            connection = await self._connection(
                session, operation.project_id, operation.connector_id
            )
            return SourceImportContext(operation, archive, connection)

    async def complete_import(
        self,
        *,
        expected: SourceImport,
        completed: SourceImport,
        candidate: ConnectedRepository,
    ) -> bool:
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(SourceImportRow).where(SourceImportRow.id == expected.id).with_for_update()
            )
            if row is None or row.status != SourceImportStatus.PENDING.value:
                return False
            current = _source_import(row)
            connection_row = await self._connection_row(
                session, current.project_id, current.connector_id, for_update=True
            )
            connection = None if connection_row is None else _connection(connection_row)
            if not _same_connection(current, connection):
                failed = current.fail(error_code="connector_disconnected")
                await self._save_import(session, failed)
                return True
            associated = await self._associate(session, candidate, connection)
            if associated.id != completed.repository_id:
                completed = current.succeed(
                    repository_id=associated.id,
                    provider_repository_id=associated.provider_repository_id,
                    slug=associated.slug.value,
                    web_url=associated.web_url,
                    default_branch=associated.default_branch,
                )
            await self._save_import(session, completed)
            await session.execute(
                delete(SourceImportArchiveRow).where(SourceImportArchiveRow.import_id == current.id)
            )
            return True

    async def fail_import(self, *, expected: SourceImport, failed: SourceImport) -> bool:
        async with self._sessions() as session, session.begin():
            row = await session.scalar(
                select(SourceImportRow).where(SourceImportRow.id == expected.id).with_for_update()
            )
            if row is None or row.status != SourceImportStatus.PENDING.value:
                return False
            await self._save_import(session, failed)
            await session.execute(
                delete(SourceImportArchiveRow).where(
                    SourceImportArchiveRow.import_id == expected.id
                )
            )
            return True

    @staticmethod
    async def _connection_row(
        session: AsyncSession, project_id: UUID, connector_id: UUID, *, for_update: bool = False
    ) -> SourceControlConnectionRow | None:
        statement = select(SourceControlConnectionRow).where(
            SourceControlConnectionRow.project_id == project_id,
            SourceControlConnectionRow.id == connector_id,
        )
        if for_update:
            statement = statement.with_for_update()
        return cast(SourceControlConnectionRow | None, await session.scalar(statement))

    @classmethod
    async def _connection(
        cls, session: AsyncSession, project_id: UUID, connector_id: UUID
    ) -> SourceControlConnection | None:
        row = await cls._connection_row(session, project_id, connector_id)
        return None if row is None else _connection(row)

    @staticmethod
    async def _associate(
        session: AsyncSession,
        candidate: ConnectedRepository,
        connection: SourceControlConnection | None,
    ) -> ConnectedRepository:
        if connection is None or not connection.connected:
            raise WorkerFailure(
                "connector_disconnected", "GitHub connector is disconnected", kind="unavailable"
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
            raise WorkerFailure(
                "connector_disconnected", "GitHub connector is disconnected", kind="unavailable"
            ) from error
        existing_row = await session.scalar(
            select(RepositoryRow)
            .where(
                RepositoryRow.project_id == candidate.project_id,
                RepositoryRow.provider_repository_id == candidate.provider_repository_id,
            )
            .with_for_update()
        )
        if existing_row is not None:
            existing = _repository(existing_row)
            if existing.connected:
                return existing
            associated = existing.reconnect(associated)
            existing_row.slug = associated.slug.value
            existing_row.web_url = associated.web_url
            existing_row.default_branch = associated.default_branch
            existing_row.connected = True
            return associated
        result = await session.execute(
            insert(RepositoryRow)
            .values(
                id=associated.id,
                project_id=associated.project_id,
                connector_id=associated.connection_id,
                provider=associated.provider.value,
                provider_repository_id=associated.provider_repository_id,
                slug=associated.slug.value,
                web_url=associated.web_url,
                default_branch=associated.default_branch,
                connected=associated.connected,
            )
            .on_conflict_do_nothing(
                index_elements=[
                    RepositoryRow.project_id,
                    RepositoryRow.provider,
                    RepositoryRow.provider_repository_id,
                ]
            )
            .returning(RepositoryRow.id)
        )
        if result.scalar_one_or_none() is not None:
            return associated
        raced_row = await session.scalar(
            select(RepositoryRow)
            .where(
                RepositoryRow.project_id == candidate.project_id,
                RepositoryRow.provider_repository_id == candidate.provider_repository_id,
            )
            .with_for_update()
        )
        raced = None if raced_row is None else _repository(raced_row)
        if raced is not None and raced.connected:
            return raced
        raise WorkerFailure(
            "repository_already_connected",
            "GitHub repository could not be connected to this project",
            kind="conflict",
        )

    @staticmethod
    async def _save_import(session: AsyncSession, operation: SourceImport) -> None:
        await session.execute(
            update(SourceImportRow)
            .where(
                SourceImportRow.id == operation.id,
                SourceImportRow.status == SourceImportStatus.PENDING.value,
            )
            .values(
                status=operation.status.value,
                repository_id=operation.repository_id,
                provider_repository_id=operation.provider_repository_id,
                slug=operation.slug,
                web_url=operation.web_url,
                default_branch=operation.default_branch,
                error_code=operation.error_code,
                completed_at=func.now(),
            )
        )


def _connection(row: SourceControlConnectionRow) -> SourceControlConnection:
    return SourceControlConnection(
        id=row.id,
        project_id=row.project_id,
        provider=SourceControlProvider(row.provider),
        account_login=row.account_login,
        connected_by=row.connected_by,
        installation_id=row.installation_id,
        account_id=row.account_id,
        connected=row.connected,
        github_user_id=row.github_user_id,
        github_user_login=row.github_user_login,
    )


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


def _repository(row: RepositoryRow) -> ConnectedRepository:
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


def _same_connection(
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
