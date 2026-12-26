"""Scoped SQL persistence for Build aggregates."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.interfaces.delivery import (
    BuildLogReader,
    BuildRepository,
    BuildRequestAttempt,
    BuildRetryAttempt,
)
from hub.application.shared.errors import ledger_unavailable
from hub.domain.delivery.build import Build, BuildCapacity, BuildStatus
from hub.domain.resources.capacity import Capacity
from hub.infra.persistence.build_mapping import (
    apply_build_lifecycle,
    build_from_row,
    build_row_from_state,
)
from hub.infra.persistence.models.build import (
    BuildExecutionLogRow,
    BuildRetryRequestRow,
    BuildRow,
)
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

    async def list(
        self,
        *,
        project_id: UUID,
        repository_id: UUID,
        after: tuple[datetime, UUID] | None,
        limit: int,
    ) -> tuple[Build, ...]:
        try:
            statement = select(BuildRow).where(
                BuildRow.project_id == project_id,
                BuildRow.repository_id == repository_id,
            )
            if after is not None:
                created_at, build_id = after
                statement = statement.where(
                    or_(
                        BuildRow.created_at < created_at,
                        and_(BuildRow.created_at == created_at, BuildRow.id < build_id),
                    )
                )
            rows = await self._session.scalars(
                statement.order_by(BuildRow.created_at.desc(), BuildRow.id.desc()).limit(limit)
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

    async def find_idempotent_request(
        self, *, project_id: UUID, requester_id: UUID, key: str
    ) -> BuildRequestAttempt | None:
        try:
            row = await self._session.scalar(
                select(BuildRow).where(
                    BuildRow.project_id == project_id,
                    BuildRow.requester_id == requester_id,
                    BuildRow.request_key == key,
                )
            )
            if row is None:
                return None
            if row.request_fingerprint is None:
                raise ValueError("Persisted build request fingerprint is missing.")
            return BuildRequestAttempt(
                build=build_from_row(row),
                request_fingerprint=row.request_fingerprint,
                replayed=True,
            )
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def add_idempotent_request(
        self,
        *,
        build: Build,
        requester_id: UUID,
        key: str,
        request_fingerprint: str,
    ) -> BuildRequestAttempt:
        try:
            row = build_row_from_state(build)
            values = {column.key: getattr(row, column.key) for column in BuildRow.__table__.columns}
            values.update(
                requester_id=requester_id,
                request_key=key,
                request_fingerprint=request_fingerprint,
            )
            inserted_id = await self._session.scalar(
                insert(BuildRow)
                .values(**values)
                .on_conflict_do_nothing(
                    index_elements=[
                        BuildRow.project_id,
                        BuildRow.requester_id,
                        BuildRow.request_key,
                    ],
                    index_where=BuildRow.request_key.is_not(None),
                )
                .returning(BuildRow.id)
            )
            if inserted_id is not None:
                return BuildRequestAttempt(
                    build=build, request_fingerprint=request_fingerprint, replayed=False
                )
            existing = await self.find_idempotent_request(
                project_id=build.project_id, requester_id=requester_id, key=key
            )
            if existing is None:
                raise ledger_unavailable()
            return existing
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def find_retry_request(
        self, *, project_id: UUID, build_id: UUID, requester_id: UUID, key: str
    ) -> BuildRetryAttempt | None:
        try:
            row = await self._session.scalar(
                select(BuildRetryRequestRow).where(
                    BuildRetryRequestRow.project_id == project_id,
                    BuildRetryRequestRow.build_id == build_id,
                    BuildRetryRequestRow.requester_id == requester_id,
                    BuildRetryRequestRow.request_key == key,
                )
            )
            if row is None:
                return None
            return BuildRetryAttempt(
                request_fingerprint=row.request_fingerprint,
                generation=row.generation,
                replayed=True,
            )
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def save_retry_request(
        self,
        *,
        build: Build,
        requester_id: UUID,
        key: str,
        request_fingerprint: str,
    ) -> BuildRetryAttempt | None:
        try:
            request_id = await self._session.scalar(
                insert(BuildRetryRequestRow)
                .values(
                    project_id=build.project_id,
                    build_id=build.id,
                    requester_id=requester_id,
                    request_key=key,
                    request_fingerprint=request_fingerprint,
                    generation=build.generation,
                )
                .on_conflict_do_nothing(
                    index_elements=[
                        BuildRetryRequestRow.project_id,
                        BuildRetryRequestRow.requester_id,
                        BuildRetryRequestRow.build_id,
                        BuildRetryRequestRow.request_key,
                    ]
                )
                .returning(BuildRetryRequestRow.id)
            )
            if request_id is None:
                return await self.find_retry_request(
                    project_id=build.project_id,
                    build_id=build.id,
                    requester_id=requester_id,
                    key=key,
                )

            row = await self._session.scalar(
                select(BuildRow)
                .where(
                    BuildRow.id == build.id,
                    BuildRow.project_id == build.project_id,
                    BuildRow.repository_id == build.repository_id,
                )
                .with_for_update()
            )
            if row is None or row.version + 1 != build.version:
                return None
            apply_build_lifecycle(row, build)
            await self._session.flush()
            return BuildRetryAttempt(
                request_fingerprint=request_fingerprint,
                generation=build.generation,
                replayed=False,
            )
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
