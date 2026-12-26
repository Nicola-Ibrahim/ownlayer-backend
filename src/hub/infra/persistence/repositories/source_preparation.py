"""Aggregate persistence for source preparations."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.interfaces.source_preparation import (
    SourcePreparationRepository,
)
from hub.domain.source_control.source_preparation import SourcePreparation, SourcePreparationStatus
from hub.infra.persistence.models.source_preparation import SourcePreparationRow
from hub.infra.persistence.source_preparation_mapping import (
    source_preparation_from_row,
    source_preparation_values,
)


class SQLAlchemySourcePreparationRepository(SourcePreparationRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def current_time(self) -> datetime:
        value = await self._session.scalar(select(func.clock_timestamp()))
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise RuntimeError("Database clock returned an invalid timestamp")
        return value.astimezone(UTC)

    async def get(self, *, project_id: UUID, preparation_id: UUID) -> SourcePreparation | None:
        row = await self._session.scalar(
            select(SourcePreparationRow).where(
                SourcePreparationRow.project_id == project_id,
                SourcePreparationRow.id == preparation_id,
            )
        )
        return None if row is None else source_preparation_from_row(row)

    async def get_active(
        self, *, project_id: UUID, repository_id: UUID
    ) -> SourcePreparation | None:
        row = await self._session.scalar(
            select(SourcePreparationRow)
            .where(
                SourcePreparationRow.project_id == project_id,
                SourcePreparationRow.repository_id == repository_id,
                SourcePreparationRow.status.in_(
                    (
                        SourcePreparationStatus.PENDING.value,
                        SourcePreparationStatus.RUNNING.value,
                    )
                ),
            )
            .order_by(SourcePreparationRow.created_at.desc())
            .limit(1)
        )
        return None if row is None else source_preparation_from_row(row)

    async def add(self, preparation: SourcePreparation) -> bool:
        result = await self._session.execute(
            insert(SourcePreparationRow)
            .values(**source_preparation_values(preparation))
            .on_conflict_do_nothing(
                index_elements=[
                    SourcePreparationRow.project_id,
                    SourcePreparationRow.repository_id,
                ],
                index_where=text("status IN ('pending', 'running')"),
            )
            .returning(SourcePreparationRow.id)
        )
        return result.scalar_one_or_none() is not None
