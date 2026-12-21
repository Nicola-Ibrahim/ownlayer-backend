"""Aggregate persistence for resource requests and lifecycle transitions."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.interfaces.resources import (
    ResourceConnectionSecret,
    ResourceRepository,
    ResourceRequestReplay,
)
from hub.application.resources.get_operation import GetOperationResult
from hub.application.resources.get_resource import GetResourceResult
from hub.application.resources.list_resources import ListResourcesResult
from hub.application.resources.reader import ResourceReader
from hub.application.shared.errors import ledger_unavailable, resource_not_found
from hub.domain.resources.capacity import Capacity, ResourceAdmission
from hub.domain.resources.idempotency import IdempotencyKey
from hub.domain.resources.operation import ResourceOperation
from hub.domain.resources.resource import Resource as DomainResource
from hub.domain.resources.resource import ResourceStatus
from hub.infra.persistence.models.project import ProjectEnvironmentRow, ProjectRow
from hub.infra.persistence.models.resources import (
    IdempotencyRecord,
    Operation,
    QuotaBudget,
    Reservation,
    ResourceSecret,
)
from hub.infra.persistence.models.resources import (
    Resource as ResourceRow,
)
from hub.infra.persistence.resource_mapping import (
    apply_resource_operation,
    apply_resource_state,
    operation_row_from_state,
    resource_from_row,
    resource_operation_from_row,
    resource_row_from_state,
)


class SQLAlchemyResourceRepository(ResourceRepository, ResourceReader):
    """Persist resource aggregates and scoped resource read models."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._locked_resources: dict[UUID, ResourceRow] = {}
        self._locked_operations: dict[UUID, Operation] = {}

    async def has_active_resources_for_environment(
        self, *, project_id: UUID, environment_id: UUID
    ) -> bool:
        try:
            count = await self._session.scalar(
                select(func.count(ResourceRow.id)).where(
                    ResourceRow.project_id == project_id,
                    ResourceRow.environment_id == environment_id,
                    ResourceRow.status != "deleted",
                )
            )
            return bool(count)
        except SQLAlchemyError as exc:
            raise ledger_unavailable() from exc

    async def initialize_project_quota(self, project_id: UUID, capacity: Capacity) -> None:
        budget = await self._session.get(QuotaBudget, ("project", str(project_id)))
        if budget is None:
            self._session.add(
                QuotaBudget(
                    scope="project",
                    scope_id=str(project_id),
                    max_resources=capacity.resources,
                    max_cpu_millis=capacity.cpu_millis,
                    max_memory_bytes=capacity.memory_bytes,
                    max_storage_bytes=capacity.storage_bytes,
                )
            )
            await self._session.flush()

    async def initialize_target_quota(self, target_id: str, capacity: Capacity) -> None:
        statement = (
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
        await self._session.execute(statement)
        await self._session.flush()

    async def replay_request(
        self, *, project_id: UUID, actor_id: UUID, route: str, key: IdempotencyKey
    ) -> ResourceRequestReplay | None:
        try:
            prior = await self._session.scalar(
                select(IdempotencyRecord).where(
                    IdempotencyRecord.user_id == actor_id,
                    IdempotencyRecord.project_id == project_id,
                    IdempotencyRecord.route == route,
                    IdempotencyRecord.key == key.value,
                )
            )
            if prior is None:
                return None
            operation = await self._session.get(Operation, prior.operation_id)
            return ResourceRequestReplay(
                request_hash=prior.request_hash,
                resource_id=prior.resource_id,
                operation=(
                    resource_operation_from_row(operation) if operation is not None else None
                ),
            )
        except SQLAlchemyError as exc:
            raise ledger_unavailable() from exc

    async def get_for_update(
        self, *, resource_id: UUID, shared_lock: bool = False
    ) -> DomainResource:
        statement = select(ResourceRow).where(ResourceRow.id == resource_id)
        statement = (
            statement.with_for_update(read=True) if shared_lock else statement.with_for_update()
        )
        resource = await self._session.scalar(statement)
        if resource is None:
            raise resource_not_found()
        self._locked_resources[resource.id] = resource
        return resource_from_row(resource)

    async def current_time(self) -> datetime:
        now = await self._session.scalar(select(func.clock_timestamp()))
        assert isinstance(now, datetime)

        return now.astimezone(UTC)

    async def save_renewal(self, updated: DomainResource) -> None:
        resource = self._locked_resources.get(updated.id)
        if resource is None or resource.project_id != updated.project_id:
            raise resource_not_found()
        apply_resource_state(resource, updated)

    async def load_deletion_operation(
        self, *, resource_id: UUID, resource_generation: int
    ) -> ResourceOperation | None:
        row = await self._session.scalar(
            select(Operation)
            .where(
                Operation.resource_id == resource_id,
                Operation.resource_generation == resource_generation,
                Operation.action == "delete",
            )
            .with_for_update()
        )
        if row is None:
            return None
        self._locked_operations[row.id] = row
        return resource_operation_from_row(row)

    async def save_deletion(
        self,
        updated: DomainResource,
        operation_state: ResourceOperation,
    ) -> None:
        resource = self._locked_resources.get(updated.id)
        if resource is None or resource.project_id != updated.project_id:
            raise resource_not_found()
        apply_resource_state(resource, updated)
        operation = self._locked_operations.get(operation_state.id)
        if operation is None:
            operation = operation_row_from_state(
                operation_state, created_at=operation_state.next_attempt_at
            )
            self._session.add(operation)
        else:
            apply_resource_operation(operation, operation_state)
        await self._session.flush()

    async def connection(self, *, resource_id: UUID) -> ResourceConnectionSecret | None:
        resource = await self._session.scalar(
            select(ResourceRow).where(ResourceRow.id == resource_id).with_for_update(read=True)
        )
        if resource is None:
            raise resource_not_found()
        secret = await self._session.get(ResourceSecret, resource.id)
        if secret is None:
            return None
        return ResourceConnectionSecret(
            resource_id=resource.id,
            ciphertext=secret.ciphertext,
            key_id=secret.key_id,
        )

    async def list_resources(
        self,
        project_id: UUID,
        after: UUID | None,
        limit: int,
        *,
        status: ResourceStatus | None = None,
    ) -> ListResourcesResult:
        try:
            statement = select(ResourceRow).where(ResourceRow.project_id == project_id)
            if after is not None:
                statement = statement.where(ResourceRow.id > after)
            if status is not None:
                statement = statement.where(ResourceRow.status == status)
            rows = await self._session.scalars(statement.order_by(ResourceRow.id).limit(limit))
            return ListResourcesResult(items=tuple(self._get_resource_result(row) for row in rows))
        except SQLAlchemyError as exc:
            raise ledger_unavailable() from exc

    async def find_resource(self, resource_id: UUID) -> GetResourceResult | None:
        try:
            row = await self._session.scalar(
                select(ResourceRow).where(ResourceRow.id == resource_id)
            )
            return None if row is None else self._get_resource_result(row)
        except SQLAlchemyError as exc:
            raise ledger_unavailable() from exc

    async def find_operation(self, operation_id: UUID) -> GetOperationResult | None:
        try:
            row = await self._session.execute(
                select(Operation, ResourceRow)
                .join(ResourceRow, ResourceRow.id == Operation.resource_id)
                .where(Operation.id == operation_id)
            )
            found = row.first()
            if found is None:
                return None
            operation, _resource = found
            return GetOperationResult(
                id=operation.id,
                resource_id=operation.resource_id,
                action=operation.action,
                status=operation.status,
                attempts=operation.attempts,
                next_attempt_at=operation.next_attempt_at,
                error_code=operation.error_code,
            )
        except SQLAlchemyError as exc:
            raise ledger_unavailable() from exc

    @staticmethod
    def _get_resource_result(row: ResourceRow) -> GetResourceResult:
        return GetResourceResult(
            id=row.id,
            project_id=row.project_id,
            environment_id=row.environment_id,
            owner_id=row.owner_id,
            display_name=row.display_name,
            template_id=row.template_id,
            target_id=row.target_id,
            size_id=row.size_id,
            desired_state=row.desired_state,
            status=row.status,
            revision=row.revision,
            created_at=row.created_at,
            expires_at=row.expires_at,
            failure_code=row.failure_code,
        )

    async def add_resource(self, resource: DomainResource) -> None:
        try:
            self._session.add(resource_row_from_state(resource))
            await self._session.flush()
        except SQLAlchemyError as exc:
            raise ledger_unavailable() from exc

    async def add_operation(self, operation: ResourceOperation, *, created_at: datetime) -> None:
        try:
            self._session.add(operation_row_from_state(operation, created_at=created_at))
            await self._session.flush()
        except SQLAlchemyError as exc:
            raise ledger_unavailable() from exc

    async def reserve_capacity(self, resource: DomainResource) -> None:
        try:
            self._session.add(
                Reservation(
                    resource_id=resource.id,
                    cpu_millis=resource.specification.cpu_millis,
                    memory_bytes=resource.specification.memory_bytes,
                    storage_bytes=resource.specification.storage_bytes,
                )
            )
            await self._session.flush()
        except SQLAlchemyError as exc:
            raise ledger_unavailable() from exc

    async def record_idempotent_request(
        self,
        *,
        actor_id: UUID,
        resource: DomainResource,
        operation_id: UUID,
        route: str,
        key: IdempotencyKey,
        request_hash: str,
    ) -> None:
        try:
            self._session.add(
                IdempotencyRecord(
                    user_id=actor_id,
                    project_id=resource.project_id,
                    route=route,
                    key=key.value,
                    request_hash=request_hash,
                    resource_id=resource.id,
                    operation_id=operation_id,
                    created_at=resource.created_at,
                )
            )
            await self._session.flush()
        except SQLAlchemyError as exc:
            raise ledger_unavailable() from exc

    async def lock_admission(
        self,
        *,
        project_id: UUID,
        resource: DomainResource,
    ) -> ResourceAdmission:
        """Lock and return project, environment, and capacity facts for domain admission."""
        try:
            registration = await self._session.scalar(
                select(ProjectRow).where(ProjectRow.id == project_id)
            )
            environment = await self._session.scalar(
                select(ProjectEnvironmentRow)
                .where(
                    ProjectEnvironmentRow.id == resource.environment_id,
                    ProjectEnvironmentRow.project_id == project_id,
                )
                .with_for_update(read=True)
            )
            quota_keys = sorted(
                (("project", str(project_id)), ("target", resource.specification.target_id))
            )
            budgets: dict[tuple[str, str], QuotaBudget | None] = {}
            for scope, scope_id in quota_keys:
                budget = await self._session.scalar(
                    select(QuotaBudget)
                    .where(QuotaBudget.scope == scope, QuotaBudget.scope_id == scope_id)
                    .with_for_update()
                )
                budgets[(scope, scope_id)] = budget

            async def usage_for(scope: str, scope_id: str) -> Capacity:
                filters = (
                    (ResourceRow.project_id == project_id,)
                    if scope == "project"
                    else (ResourceRow.target_id == resource.specification.target_id,)
                )
                totals = (
                    await self._session.execute(
                        select(
                            func.count(ResourceRow.id),
                            func.coalesce(func.sum(Reservation.cpu_millis), 0),
                            func.coalesce(func.sum(Reservation.memory_bytes), 0),
                            func.coalesce(func.sum(Reservation.storage_bytes), 0),
                        )
                        .select_from(Reservation)
                        .join(ResourceRow, ResourceRow.id == Reservation.resource_id)
                        .where(Reservation.released_at.is_(None), *filters)
                    )
                ).one()
                # PostgreSQL widens SUM(bigint) to NUMERIC and psycopg returns a
                # Decimal. The persisted quantities are integral bytes, so
                # normalize the projection before constructing the domain value.
                return Capacity(*(int(total) for total in totals))

            project_budget = budgets[("project", str(project_id))]
            target_budget = budgets[("target", resource.specification.target_id)]
            project_usage = await usage_for("project", str(project_id))
            target_usage = await usage_for("target", resource.specification.target_id)
            accepted_at = await self._session.scalar(select(func.clock_timestamp()))
            if not isinstance(accepted_at, datetime) or accepted_at.tzinfo is None:
                raise ledger_unavailable()
            return ResourceAdmission(
                project_id=project_id,
                environment_id=resource.environment_id,
                target_id=resource.specification.target_id,
                project_usage=project_usage,
                project_exists=registration is not None,
                environment_exists=environment is not None,
                environment_maximum_lifetime_seconds=(
                    environment.maximum_lifetime_seconds if environment is not None else None
                ),
                project_limit=(
                    Capacity(
                        project_budget.max_resources,
                        project_budget.max_cpu_millis,
                        project_budget.max_memory_bytes,
                        project_budget.max_storage_bytes,
                    )
                    if project_budget is not None
                    else None
                ),
                target_usage=target_usage,
                target_limit=(
                    Capacity(
                        target_budget.max_resources,
                        target_budget.max_cpu_millis,
                        target_budget.max_memory_bytes,
                        target_budget.max_storage_bytes,
                    )
                    if target_budget is not None
                    else None
                ),
                accepted_at=accepted_at.astimezone(UTC),
            )
        except SQLAlchemyError as exc:
            raise ledger_unavailable() from exc
