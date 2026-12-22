"""Scoped SQL persistence for Build aggregates."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.interfaces.delivery import BuildLogReader, BuildRepository
from hub.application.shared.errors import ledger_unavailable
from hub.domain.delivery.build import Build, BuildCapacity, BuildStatus
from hub.domain.resources.capacity import Capacity
from hub.infra.persistence.build_mapping import (
    apply_build_lifecycle,
    build_from_row,
    build_row_from_state,
)
from hub.infra.persistence.models.build import BuildExecutionLogRow, BuildRow
from hub.infra.persistence.models.resources import QuotaBudget


class SQLAlchemyBuildRepository(BuildRepository, BuildLogReader):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def current_time(self) -> datetime:
        try:
            value = await self._session.scalar(select(func.now()))
            if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
                raise RuntimeError("Database clock returned an invalid timestamp")
            return value.astimezone(UTC)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def lock_build_capacity(self, *, target_id: str, capacity: Capacity) -> BuildCapacity:
        try:
            await self._session.execute(
                insert(QuotaBudget)
                .values(
                    scope="target",
                    scope_id=target_id,
                    max_resources=capacity.resources,
                    max_cpu_millis=capacity.cpu_millis,
                    max_memory_bytes=capacity.memory_bytes,
                    max_storage_bytes=capacity.storage_bytes,
                )
                .on_conflict_do_nothing(index_elements=[QuotaBudget.scope, QuotaBudget.scope_id])
            )
            await self._session.scalar(
                select(QuotaBudget)
                .where(QuotaBudget.scope == "target", QuotaBudget.scope_id == target_id)
                .with_for_update()
            )
            active_builds = await self._session.scalar(
                select(func.count())
                .select_from(BuildRow)
                .where(
                    BuildRow.target_id == target_id,
                    BuildRow.status.in_((BuildStatus.QUEUED.value, BuildStatus.RUNNING.value)),
                )
            )
            return BuildCapacity(
                active_builds=int(active_builds or 0),
                maximum_builds=capacity.resources,
            )
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def get(self, *, project_id: UUID, repository_id: UUID, build_id: UUID) -> Build | None:
        try:
            row = await self._session.scalar(
                select(BuildRow).where(
                    BuildRow.id == build_id,
                    BuildRow.project_id == project_id,
                    BuildRow.repository_id == repository_id,
                )
            )
            return None if row is None else build_from_row(row)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def get_in_project(self, *, project_id: UUID, build_id: UUID) -> Build | None:
        try:
            row = await self._session.scalar(
                select(BuildRow).where(BuildRow.id == build_id, BuildRow.project_id == project_id)
            )
            return None if row is None else build_from_row(row)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def list(self, *, project_id: UUID, repository_id: UUID, limit: int) -> tuple[Build, ...]:
        try:
            rows = await self._session.scalars(
                select(BuildRow)
                .where(
                    BuildRow.project_id == project_id,
                    BuildRow.repository_id == repository_id,
                )
                .order_by(BuildRow.created_at.desc(), BuildRow.id.desc())
                .limit(limit)
            )
            return tuple(build_from_row(row) for row in rows)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def add(self, build: Build) -> None:
        try:
            self._session.add(build_row_from_state(build))
            await self._session.flush()
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def save(self, build: Build) -> bool:
        try:
            row = await self._session.scalar(
                select(BuildRow)
                .where(
                    BuildRow.id == build.id,
                    BuildRow.project_id == build.project_id,
                    BuildRow.repository_id == build.repository_id,
                )
                .with_for_update()
            )
            if row is None:
                return False
            if row.version + 1 != build.version:
                return False
            apply_build_lifecycle(row, build)
            await self._session.flush()
            return True
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def get_logs(
        self, *, project_id: UUID, repository_id: UUID, build_id: UUID
    ) -> str | None:
        try:
            content = await self._session.scalar(
                select(BuildExecutionLogRow.content)
                .join(BuildRow, BuildRow.id == BuildExecutionLogRow.build_id)
                .where(
                    BuildRow.project_id == project_id,
                    BuildRow.repository_id == repository_id,
                    BuildExecutionLogRow.build_id == build_id,
                    BuildExecutionLogRow.generation == BuildRow.generation,
                )
            )
            if content is not None and not isinstance(content, str):
                raise ValueError("Persisted build log content is malformed.")
            return content
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error
