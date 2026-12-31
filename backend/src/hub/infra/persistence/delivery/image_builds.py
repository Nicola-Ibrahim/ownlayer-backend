"""Scoped SQL persistence for ImageBuild aggregates."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.interfaces.delivery import (
    ImageBuildRepository,
    ImageBuildRequestAttempt,
    ImageBuildRetryAttempt,
)
from hub.domain.delivery.image_build import ImageBuild, ImageBuildCapacity, ImageBuildStatus
from hub.domain.resources.capacity import Capacity
from hub.infra.persistence.delivery.image_build_models import (
    ImageBuildExecutionLogRow,
    ImageBuildRetryRequestRow,
    ImageBuildRow,
)
from hub.infra.persistence.delivery.mapping import (
    apply_image_build_lifecycle,
    image_build_from_row,
    image_build_row_from_state,
)
from hub.infra.persistence.resources.models import QuotaBudgetRow
from shared.db.database_time import database_now
from shared.db.errors import DatabaseFailure


class SQLAlchemyImageBuildRepository(ImageBuildRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def current_time(self) -> datetime:
        return await database_now(self._session)

    async def get_for_execution_context(self, *, build_id: UUID) -> ImageBuild | None:
        row = await self._session.scalar(select(ImageBuildRow).where(ImageBuildRow.id == build_id))
        return None if row is None else image_build_from_row(row)

    async def lock_build_capacity(
        self, *, target_id: str, capacity: Capacity
    ) -> ImageBuildCapacity:
        await self._session.execute(
            insert(QuotaBudgetRow)
            .values(
                scope="target",
                scope_id=target_id,
                max_resources=capacity.resources,
                max_cpu_millis=capacity.cpu_millis,
                max_memory_bytes=capacity.memory_bytes,
                max_storage_bytes=capacity.storage_bytes,
            )
            .on_conflict_do_nothing(index_elements=[QuotaBudgetRow.scope, QuotaBudgetRow.scope_id])
        )
        await self._session.scalar(
            select(QuotaBudgetRow)
            .where(QuotaBudgetRow.scope == "target", QuotaBudgetRow.scope_id == target_id)
            .with_for_update()
        )
        active_builds = await self._session.scalar(
            select(func.count())
            .select_from(ImageBuildRow)
            .where(
                ImageBuildRow.target_id == target_id,
                ImageBuildRow.status.in_(
                    (ImageBuildStatus.QUEUED.value, ImageBuildStatus.RUNNING.value)
                ),
            )
        )
        return ImageBuildCapacity(
            active_builds=int(active_builds or 0),
            maximum_builds=capacity.resources,
        )

    async def get(
        self, *, project_id: UUID, repository_id: UUID, build_id: UUID
    ) -> ImageBuild | None:
        row = await self._session.scalar(
            select(ImageBuildRow).where(
                ImageBuildRow.id == build_id,
                ImageBuildRow.project_id == project_id,
                ImageBuildRow.repository_id == repository_id,
            )
        )
        return None if row is None else image_build_from_row(row)

    async def get_in_project(self, *, project_id: UUID, build_id: UUID) -> ImageBuild | None:
        row = await self._session.scalar(
            select(ImageBuildRow).where(
                ImageBuildRow.id == build_id, ImageBuildRow.project_id == project_id
            )
        )
        return None if row is None else image_build_from_row(row)

    async def get_in_project_for_update(
        self, *, project_id: UUID, build_id: UUID
    ) -> ImageBuild | None:
        row = await self._session.scalar(
            select(ImageBuildRow)
            .where(ImageBuildRow.id == build_id, ImageBuildRow.project_id == project_id)
            .with_for_update()
        )
        return None if row is None else image_build_from_row(row)

    async def list(
        self,
        *,
        project_id: UUID,
        repository_id: UUID,
        after: tuple[datetime, UUID] | None,
        limit: int,
    ) -> tuple[ImageBuild, ...]:
        statement = select(ImageBuildRow).where(
            ImageBuildRow.project_id == project_id,
            ImageBuildRow.repository_id == repository_id,
        )
        if after is not None:
            created_at, build_id = after
            statement = statement.where(
                or_(
                    ImageBuildRow.created_at < created_at,
                    and_(ImageBuildRow.created_at == created_at, ImageBuildRow.id < build_id),
                )
            )
        rows = await self._session.scalars(
            statement.order_by(ImageBuildRow.created_at.desc(), ImageBuildRow.id.desc()).limit(
                limit
            )
        )
        return tuple(image_build_from_row(row) for row in rows)

    async def add(self, build: ImageBuild) -> None:
        self._session.add(image_build_row_from_state(build))
        await self._session.flush()

    async def find_idempotent_request(
        self, *, project_id: UUID, requester_id: UUID, key: str
    ) -> ImageBuildRequestAttempt | None:
        row = await self._session.scalar(
            select(ImageBuildRow).where(
                ImageBuildRow.project_id == project_id,
                ImageBuildRow.requester_id == requester_id,
                ImageBuildRow.request_key == key,
            )
        )
        if row is None:
            return None
        return ImageBuildRequestAttempt(
            build=image_build_from_row(row),
            replayed=True,
        )

    async def add_idempotent_request(
        self,
        *,
        build: ImageBuild,
        requester_id: UUID,
        key: str,
    ) -> ImageBuildRequestAttempt:
        row = image_build_row_from_state(build)
        values = {
            column.key: getattr(row, column.key) for column in ImageBuildRow.__table__.columns
        }
        values.update(
            requester_id=requester_id,
            request_key=key,
        )
        inserted_id = await self._session.scalar(
            insert(ImageBuildRow)
            .values(**values)
            .on_conflict_do_nothing(
                index_elements=[
                    ImageBuildRow.project_id,
                    ImageBuildRow.requester_id,
                    ImageBuildRow.request_key,
                ],
                index_where=ImageBuildRow.request_key.is_not(None),
            )
            .returning(ImageBuildRow.id)
        )
        if inserted_id is not None:
            return ImageBuildRequestAttempt(build=build, replayed=False)
        existing = await self.find_idempotent_request(
            project_id=build.project_id, requester_id=requester_id, key=key
        )
        if existing is None:
            raise DatabaseFailure(details={"operation": "load_inserted_build_request"})
        return existing

    async def find_retry_request(
        self, *, project_id: UUID, build_id: UUID, requester_id: UUID, key: str
    ) -> ImageBuildRetryAttempt | None:
        row = await self._session.scalar(
            select(ImageBuildRetryRequestRow).where(
                ImageBuildRetryRequestRow.project_id == project_id,
                ImageBuildRetryRequestRow.build_id == build_id,
                ImageBuildRetryRequestRow.requester_id == requester_id,
                ImageBuildRetryRequestRow.request_key == key,
            )
        )
        if row is None:
            return None
        return ImageBuildRetryAttempt(
            generation=row.generation,
            replayed=True,
        )

    async def save_retry_request(
        self,
        *,
        build: ImageBuild,
        requester_id: UUID,
        key: str,
    ) -> ImageBuildRetryAttempt | None:
        request_id = await self._session.scalar(
            insert(ImageBuildRetryRequestRow)
            .values(
                project_id=build.project_id,
                build_id=build.id,
                requester_id=requester_id,
                request_key=key,
                generation=build.generation,
            )
            .on_conflict_do_nothing(
                index_elements=[
                    ImageBuildRetryRequestRow.project_id,
                    ImageBuildRetryRequestRow.requester_id,
                    ImageBuildRetryRequestRow.build_id,
                    ImageBuildRetryRequestRow.request_key,
                ]
            )
            .returning(ImageBuildRetryRequestRow.id)
        )
        if request_id is None:
            return await self.find_retry_request(
                project_id=build.project_id,
                build_id=build.id,
                requester_id=requester_id,
                key=key,
            )

        row = await self._session.scalar(
            select(ImageBuildRow)
            .where(
                ImageBuildRow.id == build.id,
                ImageBuildRow.project_id == build.project_id,
                ImageBuildRow.repository_id == build.repository_id,
            )
            .with_for_update()
        )
        if row is None or row.version + 1 != build.version:
            return None
        apply_image_build_lifecycle(row, build)
        await self._session.flush()
        return ImageBuildRetryAttempt(
            generation=build.generation,
            replayed=False,
        )

    async def save(self, build: ImageBuild) -> bool:
        row = await self._session.scalar(
            select(ImageBuildRow)
            .where(
                ImageBuildRow.id == build.id,
                ImageBuildRow.project_id == build.project_id,
                ImageBuildRow.repository_id == build.repository_id,
            )
            .with_for_update()
        )
        if row is None:
            return False
        if row.version + 1 != build.version:
            return False
        apply_image_build_lifecycle(row, build)
        await self._session.flush()
        return True

    async def save_execution_result(self, build: ImageBuild, *, build_log: str | None) -> bool:
        if build_log is not None and len(build_log.encode("utf-8")) > 65_536:
            raise ValueError("Build execution log exceeds the persistence limit.")
        if not await self.save(build):
            return False
        if build_log is not None:
            await self._session.execute(
                insert(ImageBuildExecutionLogRow)
                .values(build_id=build.id, generation=build.generation, content=build_log)
                .on_conflict_do_update(
                    index_elements=[ImageBuildExecutionLogRow.build_id],
                    set_={"generation": build.generation, "content": build_log},
                )
            )
        return True

    async def get_logs(
        self, *, project_id: UUID, repository_id: UUID, build_id: UUID
    ) -> str | None:
        content = await self._session.scalar(
            select(ImageBuildExecutionLogRow.content)
            .join(ImageBuildRow, ImageBuildRow.id == ImageBuildExecutionLogRow.build_id)
            .where(
                ImageBuildRow.project_id == project_id,
                ImageBuildRow.repository_id == repository_id,
                ImageBuildExecutionLogRow.build_id == build_id,
                ImageBuildExecutionLogRow.generation == ImageBuildRow.generation,
            )
        )
        if content is not None and not isinstance(content, str):
            raise ValueError("Persisted build log content is malformed.")
        return content
