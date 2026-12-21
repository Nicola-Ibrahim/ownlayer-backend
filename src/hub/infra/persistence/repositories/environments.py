"""Scoped SQL persistence for environment-instance aggregates."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select, tuple_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.environments.queries import EnvironmentInstanceResult
from hub.application.interfaces.environments import (
    EnvironmentInstanceReader,
    EnvironmentInstanceRepository,
)
from hub.application.shared.errors import ledger_unavailable
from hub.domain.environments.instance import EnvironmentInstance, EnvironmentInstanceStatus
from hub.infra.persistence.environment_mapping import (
    environment_instance_associations,
    environment_instance_from_rows,
    environment_instance_row_from_state,
)
from hub.infra.persistence.models.deployments import EnvironmentInstanceDeploymentRow
from hub.infra.persistence.models.environments import (
    EnvironmentInstanceResourceRow,
    EnvironmentInstanceRow,
)


class SQLAlchemyEnvironmentInstanceRepository(
    EnvironmentInstanceRepository, EnvironmentInstanceReader
):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def current_time(self) -> datetime:
        try:
            value = await self._session.scalar(select(func.now()))
            if value is None:
                raise ledger_unavailable()
            return value
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def lock_request(self, *, project_id: UUID, instance_id: UUID) -> None:
        try:
            lock_key = f"environment-preview:{project_id}:{instance_id}"
            await self._session.execute(
                select(func.pg_advisory_xact_lock(func.hashtextextended(lock_key, 0)))
            )
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def get(self, *, project_id: UUID, instance_id: UUID) -> EnvironmentInstance | None:
        try:
            row = await self._session.scalar(
                select(EnvironmentInstanceRow).where(
                    EnvironmentInstanceRow.project_id == project_id,
                    EnvironmentInstanceRow.id == instance_id,
                )
            )
            if row is None:
                return None
            return await self._reconstruct(row)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def get_for_build(
        self, *, project_id: UUID, build_id: UUID
    ) -> EnvironmentInstance | None:
        try:
            row = await self._session.scalar(
                select(EnvironmentInstanceRow).where(
                    EnvironmentInstanceRow.project_id == project_id,
                    EnvironmentInstanceRow.build_id == build_id,
                )
            )
            return None if row is None else await self._reconstruct(row)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def has_instances_for_definition(self, *, project_id: UUID, definition_id: UUID) -> bool:
        try:
            return bool(
                await self._session.scalar(
                    select(EnvironmentInstanceRow.id)
                    .where(
                        EnvironmentInstanceRow.project_id == project_id,
                        EnvironmentInstanceRow.definition_id == definition_id,
                        EnvironmentInstanceRow.status != EnvironmentInstanceStatus.DELETED.value,
                    )
                    .limit(1)
                )
            )
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def get_result(
        self, *, project_id: UUID, instance_id: UUID
    ) -> EnvironmentInstanceResult | None:
        try:
            row = await self._session.scalar(
                select(EnvironmentInstanceRow).where(
                    EnvironmentInstanceRow.project_id == project_id,
                    EnvironmentInstanceRow.id == instance_id,
                )
            )
            if row is None:
                return None
            resources = tuple(
                await self._session.scalars(
                    select(EnvironmentInstanceResourceRow.resource_id)
                    .where(
                        EnvironmentInstanceResourceRow.project_id == project_id,
                        EnvironmentInstanceResourceRow.environment_id == instance_id,
                    )
                    .order_by(EnvironmentInstanceResourceRow.resource_id)
                )
            )
            deployments = tuple(
                await self._session.scalars(
                    select(EnvironmentInstanceDeploymentRow.deployment_id)
                    .where(
                        EnvironmentInstanceDeploymentRow.project_id == project_id,
                        EnvironmentInstanceDeploymentRow.environment_id == instance_id,
                    )
                    .order_by(EnvironmentInstanceDeploymentRow.deployment_id)
                )
            )
            return self._read_result(row, resources, deployments)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def add(self, instance: EnvironmentInstance) -> None:
        try:
            self._session.add(environment_instance_row_from_state(instance))
            resources, deployments = environment_instance_associations(instance)
            self._session.add_all((*resources, *deployments))
            await self._session.flush()
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def save(self, instance: EnvironmentInstance) -> bool:
        try:
            row = await self._session.scalar(
                select(EnvironmentInstanceRow)
                .where(
                    EnvironmentInstanceRow.project_id == instance.project_id,
                    EnvironmentInstanceRow.id == instance.id,
                )
                .with_for_update()
            )
            if row is None or row.version + 1 != instance.version:
                return False
            self._apply(instance, row)
            resources, deployments = environment_instance_associations(instance)
            await self._sync_resources(instance, resources)
            await self._sync_deployments(instance, deployments)
            await self._session.flush()
            return True
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def expired(self, *, now: datetime, limit: int) -> tuple[tuple[UUID, UUID], ...]:
        try:
            rows = await self._session.execute(
                select(EnvironmentInstanceRow.project_id, EnvironmentInstanceRow.id)
                .where(
                    EnvironmentInstanceRow.expires_at <= now,
                    EnvironmentInstanceRow.status.in_(
                        ("requested", "building", "preparing", "ready", "failed")
                    ),
                )
                .order_by(EnvironmentInstanceRow.expires_at, EnvironmentInstanceRow.id)
                .limit(limit)
            )
            return tuple((project_id, instance_id) for project_id, instance_id in rows)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def preview_instances(
        self, *, after: UUID | None, limit: int
    ) -> tuple[EnvironmentInstance, ...]:
        try:
            statement = select(EnvironmentInstanceRow).where(
                EnvironmentInstanceRow.pull_request_number.is_not(None),
                EnvironmentInstanceRow.status.in_(
                    ("requested", "building", "preparing", "ready", "failed")
                ),
            )
            if after is not None:
                statement = statement.where(EnvironmentInstanceRow.id > after)
            rows = tuple(
                await self._session.scalars(
                    statement.order_by(EnvironmentInstanceRow.id).limit(max(1, min(limit, 500)))
                )
            )
            return await reconstruct_environment_instances(self._session, rows)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def preview_instances_for_pull_request(
        self, *, repository_id: UUID, pull_request_number: int
    ) -> tuple[EnvironmentInstance, ...]:
        try:
            rows = tuple(
                await self._session.scalars(
                    select(EnvironmentInstanceRow)
                    .where(
                        EnvironmentInstanceRow.source_repository_id == repository_id,
                        EnvironmentInstanceRow.pull_request_number == pull_request_number,
                        EnvironmentInstanceRow.status.in_(
                            ("requested", "building", "preparing", "ready", "failed")
                        ),
                    )
                    .order_by(EnvironmentInstanceRow.id)
                )
            )
            return await reconstruct_environment_instances(self._session, rows)
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def list(
        self,
        *,
        project_id: UUID,
        after: UUID | None,
        limit: int,
        status: EnvironmentInstanceStatus | None,
    ) -> tuple[EnvironmentInstanceResult, ...]:
        try:
            statement = select(EnvironmentInstanceRow).where(
                EnvironmentInstanceRow.project_id == project_id
            )
            if after is not None:
                statement = statement.where(EnvironmentInstanceRow.id > after)
            if status is not None:
                statement = statement.where(EnvironmentInstanceRow.status == status.value)
            rows = tuple(
                await self._session.scalars(
                    statement.order_by(EnvironmentInstanceRow.id).limit(limit)
                )
            )
            if not rows:
                return ()
            instance_ids = tuple(row.id for row in rows)
            resource_rows = await self._session.execute(
                select(
                    EnvironmentInstanceResourceRow.environment_id,
                    EnvironmentInstanceResourceRow.resource_id,
                )
                .where(
                    EnvironmentInstanceResourceRow.project_id == project_id,
                    EnvironmentInstanceResourceRow.environment_id.in_(instance_ids),
                )
                .order_by(
                    EnvironmentInstanceResourceRow.environment_id,
                    EnvironmentInstanceResourceRow.resource_id,
                )
            )
            deployment_rows = await self._session.execute(
                select(
                    EnvironmentInstanceDeploymentRow.environment_id,
                    EnvironmentInstanceDeploymentRow.deployment_id,
                )
                .where(
                    EnvironmentInstanceDeploymentRow.project_id == project_id,
                    EnvironmentInstanceDeploymentRow.environment_id.in_(instance_ids),
                )
                .order_by(
                    EnvironmentInstanceDeploymentRow.environment_id,
                    EnvironmentInstanceDeploymentRow.deployment_id,
                )
            )
            resources_by_instance: dict[UUID, list[UUID]] = {}
            deployments_by_instance: dict[UUID, list[UUID]] = {}
            for instance_id, resource_id in resource_rows:
                resources_by_instance.setdefault(instance_id, []).append(resource_id)
            for instance_id, deployment_id in deployment_rows:
                deployments_by_instance.setdefault(instance_id, []).append(deployment_id)
            return tuple(
                self._read_result(
                    row,
                    tuple(resources_by_instance.get(row.id, ())),
                    tuple(deployments_by_instance.get(row.id, ())),
                )
                for row in rows
            )
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    @staticmethod
    def _read_result(
        row: EnvironmentInstanceRow,
        resource_ids: tuple[UUID, ...],
        deployment_ids: tuple[UUID, ...],
    ) -> EnvironmentInstanceResult:
        return EnvironmentInstanceResult(
            id=row.id,
            project_id=row.project_id,
            definition_id=row.definition_id,
            owner_id=row.owner_id,
            source_repository_id=row.source_repository_id,
            source_revision=row.source_commit_sha,
            build_id=row.build_id,
            build_ready=row.build_ready,
            pull_request_number=row.pull_request_number,
            database_version=row.database_version,
            resource_ids=resource_ids,
            deployment_ids=deployment_ids,
            status=EnvironmentInstanceStatus(row.status),
            generation=row.generation,
            created_at=row.created_at,
            expires_at=row.expires_at,
            completed_at=row.completed_at,
            cleanup_requested_at=row.cleanup_requested_at,
            failure_code=row.failure_code,
        )

    async def _reconstruct(self, row: EnvironmentInstanceRow) -> EnvironmentInstance:
        return await reconstruct_environment_instance(self._session, row)

    async def _sync_resources(
        self,
        instance: EnvironmentInstance,
        desired: tuple[EnvironmentInstanceResourceRow, ...],
    ) -> None:
        current = tuple(
            await self._session.scalars(
                select(EnvironmentInstanceResourceRow)
                .where(
                    EnvironmentInstanceResourceRow.project_id == instance.project_id,
                    EnvironmentInstanceResourceRow.environment_id == instance.id,
                )
                .with_for_update()
            )
        )
        desired_by_id = {row.resource_id: row for row in desired}
        current_by_id = {row.resource_id: row for row in current}
        for resource_id, row in current_by_id.items():
            replacement = desired_by_id.pop(resource_id, None)
            if replacement is None:
                await self._session.delete(row)
            else:
                row.ready = replacement.ready
                row.cleanup_pending = replacement.cleanup_pending
        self._session.add_all(desired_by_id.values())

    async def _sync_deployments(
        self,
        instance: EnvironmentInstance,
        desired: tuple[EnvironmentInstanceDeploymentRow, ...],
    ) -> None:
        current = tuple(
            await self._session.scalars(
                select(EnvironmentInstanceDeploymentRow)
                .where(
                    EnvironmentInstanceDeploymentRow.project_id == instance.project_id,
                    EnvironmentInstanceDeploymentRow.environment_id == instance.id,
                )
                .with_for_update()
            )
        )
        desired_by_id = {row.deployment_id: row for row in desired}
        current_by_id = {row.deployment_id: row for row in current}
        for deployment_id, row in current_by_id.items():
            replacement = desired_by_id.pop(deployment_id, None)
            if replacement is None:
                await self._session.delete(row)
            else:
                row.ready = replacement.ready
                row.cleanup_pending = replacement.cleanup_pending
        self._session.add_all(desired_by_id.values())

    @staticmethod
    def _apply(instance: EnvironmentInstance, row: EnvironmentInstanceRow) -> None:
        row.status = instance.status.value
        row.build_id = instance.build_id
        row.build_ready = instance.build_ready
        row.generation = instance.generation
        row.version = instance.version
        row.completed_at = instance.completed_at
        row.cleanup_requested_at = instance.cleanup_requested_at
        row.failure_code = instance.failure_code


async def reconstruct_environment_instance(
    session: AsyncSession, row: EnvironmentInstanceRow
) -> EnvironmentInstance:
    return (await reconstruct_environment_instances(session, (row,)))[0]


async def reconstruct_environment_instances(
    session: AsyncSession, rows: tuple[EnvironmentInstanceRow, ...]
) -> tuple[EnvironmentInstance, ...]:
    """Rebuild environment aggregates using batched association reads."""
    if not rows:
        return ()
    by_id = {row.id: row for row in rows}
    environment_keys = tuple((row.project_id, row.id) for row in rows)
    resources = tuple(
        await session.scalars(
            select(EnvironmentInstanceResourceRow)
            .where(
                tuple_(
                    EnvironmentInstanceResourceRow.project_id,
                    EnvironmentInstanceResourceRow.environment_id,
                ).in_(environment_keys)
            )
            .order_by(
                EnvironmentInstanceResourceRow.environment_id,
                EnvironmentInstanceResourceRow.resource_id,
            )
        )
    )
    deployments = tuple(
        await session.scalars(
            select(EnvironmentInstanceDeploymentRow)
            .where(
                tuple_(
                    EnvironmentInstanceDeploymentRow.project_id,
                    EnvironmentInstanceDeploymentRow.environment_id,
                ).in_(environment_keys)
            )
            .order_by(
                EnvironmentInstanceDeploymentRow.environment_id,
                EnvironmentInstanceDeploymentRow.deployment_id,
            )
        )
    )
    resources_by_environment: dict[UUID, list[EnvironmentInstanceResourceRow]] = {
        instance_id: [] for instance_id in by_id
    }
    deployments_by_environment: dict[UUID, list[EnvironmentInstanceDeploymentRow]] = {
        instance_id: [] for instance_id in by_id
    }
    for resource_association in resources:
        if resource_association.project_id == by_id[resource_association.environment_id].project_id:
            resources_by_environment[resource_association.environment_id].append(
                resource_association
            )
    for deployment_association in deployments:
        if (
            deployment_association.project_id
            == by_id[deployment_association.environment_id].project_id
        ):
            deployments_by_environment[deployment_association.environment_id].append(
                deployment_association
            )
    return tuple(
        environment_instance_from_rows(
            row,
            tuple(resources_by_environment[row.id]),
            tuple(deployments_by_environment[row.id]),
        )
        for row in rows
    )
