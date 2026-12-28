from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.interfaces.source_control import ConnectedRepositoryStore
from hub.domain.source_control.connection import SourceControlProvider
from hub.domain.source_control.repository import ConnectedRepository, RepositorySlug
from hub.domain.source_control.repository_access import RepositoryAccess
from shared.infra.persistence.hub.projects.models import ProjectRow
from shared.infra.persistence.hub.source_control.models import RepositoryAccessRow, RepositoryRow


class SQLAlchemyConnectedRepositoryStore(ConnectedRepositoryStore):
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_repositories_for_connector(
        self, *, project_id: UUID, connector_id: UUID, for_update: bool = False
    ) -> tuple[ConnectedRepository, ...]:
        statement = (
            select(RepositoryRow)
            .where(
                RepositoryRow.project_id == project_id,
                RepositoryRow.connector_id == connector_id,
            )
            .order_by(RepositoryRow.id)
        )
        if for_update:
            statement = statement.with_for_update()
        rows = await self.session.scalars(statement)
        return tuple(self._repository_from_row(row) for row in rows)

    async def connect_repository(self, repository: ConnectedRepository) -> bool:
        row = await self.session.scalar(
            select(RepositoryRow)
            .where(
                RepositoryRow.project_id == repository.project_id,
                RepositoryRow.provider == repository.provider.value,
                RepositoryRow.provider_repository_id == repository.provider_repository_id,
            )
            .with_for_update()
        )
        if row is None:
            result = await self.session.execute(
                insert(RepositoryRow)
                .values(
                    id=repository.id,
                    project_id=repository.project_id,
                    connector_id=repository.connection_id,
                    provider=repository.provider.value,
                    provider_repository_id=repository.provider_repository_id,
                    slug=repository.slug.value,
                    web_url=repository.web_url,
                    default_branch=repository.default_branch,
                    connected=repository.connected,
                    connected_at=func.now(),
                )
                .on_conflict_do_nothing(
                    index_elements=[
                        RepositoryRow.project_id,
                        RepositoryRow.provider,
                        RepositoryRow.provider_repository_id,
                    ]
                )
            )
            return bool(result.rowcount == 1)  # type: ignore[attr-defined]
        if row.id != repository.id or row.connector_id != repository.connection_id or row.connected:
            return False
        result = await self.session.execute(
            update(RepositoryRow)
            .where(
                RepositoryRow.id == repository.id,
                RepositoryRow.project_id == repository.project_id,
                RepositoryRow.connector_id == repository.connection_id,
                RepositoryRow.provider == repository.provider.value,
                RepositoryRow.provider_repository_id == repository.provider_repository_id,
                RepositoryRow.connected.is_(False),
            )
            .values(
                slug=repository.slug.value,
                web_url=repository.web_url,
                default_branch=repository.default_branch,
                connected=repository.connected,
                connected_at=func.now(),
            )
        )
        return bool(result.rowcount == 1)  # type: ignore[attr-defined]

    async def get_repository_state(
        self, *, project_id: UUID, repository_id: UUID
    ) -> ConnectedRepository | None:
        row = await self.session.scalar(
            select(RepositoryRow)
            .where(
                RepositoryRow.id == repository_id,
                RepositoryRow.project_id == project_id,
            )
            .with_for_update()
        )
        return None if row is None else self._repository_from_row(row)

    async def get_repository_by_provider_id(
        self, *, project_id: UUID, connector_id: UUID, provider_repository_id: str
    ) -> ConnectedRepository | None:
        row = await self.session.scalar(
            select(RepositoryRow)
            .where(
                RepositoryRow.project_id == project_id,
                RepositoryRow.connector_id == connector_id,
                RepositoryRow.provider_repository_id == provider_repository_id,
            )
            .with_for_update()
        )
        return None if row is None else self._repository_from_row(row)

    async def connected_provider_repository_ids(
        self, *, project_id: UUID, connector_id: UUID
    ) -> frozenset[str]:
        rows = await self.session.scalars(
            select(RepositoryRow.provider_repository_id).where(
                RepositoryRow.project_id == project_id,
                RepositoryRow.connector_id == connector_id,
                RepositoryRow.connected.is_(True),
            )
        )
        return frozenset(rows)

    async def save_repository(self, repository: ConnectedRepository) -> bool:
        result = await self.session.execute(
            update(RepositoryRow)
            .where(
                RepositoryRow.id == repository.id,
                RepositoryRow.project_id == repository.project_id,
            )
            .values(connected=repository.connected)
        )
        return bool(result.rowcount == 1)  # type: ignore[attr-defined]

    async def revoke_all_repository_access(self, *, project_id: UUID, repository_id: UUID) -> None:
        repository_ids = select(RepositoryRow.id).where(
            RepositoryRow.project_id == project_id,
            RepositoryRow.id == repository_id,
        )
        await self.session.execute(
            delete(RepositoryAccessRow).where(
                RepositoryAccessRow.repository_id == repository_ids.scalar_subquery()
            )
        )

    async def grant_repository_access(self, access: RepositoryAccess) -> None:
        statement = insert(RepositoryAccessRow).values(
            project_id=access.project_id,
            repository_id=access.repository_id,
            user_id=access.user_id,
            role=access.role.value,
        )
        await self.session.execute(
            statement.on_conflict_do_update(
                index_elements=[
                    RepositoryAccessRow.repository_id,
                    RepositoryAccessRow.user_id,
                ],
                set_={
                    "project_id": statement.excluded.project_id,
                    "role": access.role.value,
                },
            )
        )

    async def revoke_repository_access(
        self, *, project_id: UUID, repository_id: UUID, user_id: UUID
    ) -> None:
        project = await self.session.scalar(
            select(ProjectRow).where(ProjectRow.id == project_id).with_for_update()
        )
        if project is None:
            return
        repository = await self.session.scalar(
            select(RepositoryRow)
            .where(
                RepositoryRow.id == repository_id,
                RepositoryRow.project_id == project_id,
            )
            .with_for_update()
        )
        if repository is None:
            return
        await self.session.execute(
            delete(RepositoryAccessRow).where(
                RepositoryAccessRow.repository_id == repository_id,
                RepositoryAccessRow.user_id == user_id,
            )
        )

    async def find_repositories_by_provider_id(
        self, *, provider_repository_id: str
    ) -> tuple[ConnectedRepository, ...]:
        rows = await self.session.scalars(
            select(RepositoryRow).where(
                RepositoryRow.provider == SourceControlProvider.GITHUB.value,
                RepositoryRow.provider_repository_id == provider_repository_id,
            )
        )
        return tuple(self._repository_from_row(row) for row in rows)

    @staticmethod
    def _repository_from_row(row: RepositoryRow) -> ConnectedRepository:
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
