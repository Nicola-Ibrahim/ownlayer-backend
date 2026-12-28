"""Aggregate persistence for resource requests and lifecycle transitions."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.selectable import Subquery

from hub.application.interfaces.resources import (
    ResourceConnectionSecret,
    ResourceRepository,
    ResourceRequestReplay,
)
from hub.application.resources.get_resource import GetResourceResult, ResourceOperationReference
from hub.application.resources.get_resource_operation import GetResourceOperationResult
from hub.application.resources.list_resources import ListResourcesResult
from hub.application.shared.errors import resource_not_found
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
from shared.db.errors import DatabaseFailure


class SQLAlchemyResourceRepository(ResourceRepository):
    """Persist resource state and its coordinated admission records."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._locked_resources: dict[UUID, ResourceRow] = {}
        self._locked_operations: dict[UUID, Operation] = {}

    async def has_active_resources_for_environment(
        self, *, project_id: UUID, environment_id: UUID
    ) -> bool:
        resource_id = await self._session.scalar(
            select(ResourceRow.id)
            .where(
                ResourceRow.project_id == project_id,
                ResourceRow.environment_id == environment_id,
                ResourceRow.status != ResourceStatus.DELETED.value,
            )
            .limit(1)
        )
        return resource_id is not None

    async def list_resources(
        self,
        project_id: UUID,
        after: UUID | None,
        limit: int,
        *,
        status: ResourceStatus | None = None,
    ) -> ListResourcesResult:
        operation = self._current_operations()
        statement = select(
            ResourceRow,
            operation.c.operation_id,
            operation.c.operation_status,
        ).outerjoin(
            operation,
            and_(operation.c.resource_id == ResourceRow.id, operation.c.rank == 1),
        )
        statement = statement.where(ResourceRow.project_id == project_id)
        if after is not None:
            statement = statement.where(ResourceRow.id > after)
        if status is not None:
            statement = statement.where(ResourceRow.status == status.value)
        rows = (await self._session.execute(statement.order_by(ResourceRow.id).limit(limit))).all()
        return ListResourcesResult(
            items=tuple(
                self._resource_result(row, operation_id, operation_status)
                for row, operation_id, operation_status in rows
            )
        )

    async def find_resource(
        self, resource_id: UUID, *, project_id: UUID
    ) -> GetResourceResult | None:
        operation = self._current_operations()
        row = (
            await self._session.execute(
                select(ResourceRow, operation.c.operation_id, operation.c.operation_status)
                .outerjoin(
                    operation,
                    and_(operation.c.resource_id == ResourceRow.id, operation.c.rank == 1),
                )
                .where(ResourceRow.id == resource_id, ResourceRow.project_id == project_id)
            )
        ).one_or_none()
        return None if row is None else self._resource_result(row[0], row[1], row[2])

    async def find_operation(
        self, operation_id: UUID, *, project_id: UUID
    ) -> GetResourceOperationResult | None:
        row = await self._session.scalar(
            select(Operation)
            .join(ResourceRow, ResourceRow.id == Operation.resource_id)
            .where(Operation.id == operation_id, ResourceRow.project_id == project_id)
        )
        if row is None:
            return None
        return GetResourceOperationResult(
            id=row.id,
            resource_id=row.resource_id,
            action=row.action,
            status=row.status,
            attempts=row.attempts,
            next_attempt_at=row.next_attempt_at,
            error_code=row.error_code,
        )

    async def connection(
        self, *, project_id: UUID, resource_id: UUID
    ) -> ResourceConnectionSecret | None:
        resource = await self._session.scalar(
            select(ResourceRow)
            .where(ResourceRow.id == resource_id, ResourceRow.project_id == project_id)
            .with_for_update(read=True)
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
        resource_row = await self._session.scalar(
            select(ResourceRow).where(
                ResourceRow.id == prior.resource_id,
                ResourceRow.project_id == project_id,
            )
        )
        operation = await self._session.get(Operation, prior.operation_id)
        return ResourceRequestReplay(
            resource=resource_from_row(resource_row) if resource_row is not None else None,
            operation=(resource_operation_from_row(operation) if operation is not None else None),
            requested_ttl_seconds=prior.requested_ttl_seconds,
        )

    async def get_for_update(
        self, *, resource_id: UUID, project_id: UUID, shared_lock: bool = False
    ) -> DomainResource:
        statement = select(ResourceRow).where(
            ResourceRow.id == resource_id, ResourceRow.project_id == project_id
        )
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

    async def add_resource(self, resource: DomainResource) -> None:
        self._session.add(resource_row_from_state(resource))
        await self._session.flush()

    async def add_operation(self, operation: ResourceOperation, *, created_at: datetime) -> None:
        self._session.add(operation_row_from_state(operation, created_at=created_at))
        await self._session.flush()

    async def reserve_capacity(self, resource: DomainResource) -> None:
        self._session.add(
            Reservation(
                resource_id=resource.id,
                cpu_millis=resource.specification.cpu_millis,
                memory_bytes=resource.specification.memory_bytes,
                storage_bytes=resource.specification.storage_bytes,
            )
        )
        await self._session.flush()

    async def record_idempotent_request(
        self,
        *,
        actor_id: UUID,
        resource: DomainResource,
        operation_id: UUID,
        route: str,
        key: IdempotencyKey,
        requested_ttl_seconds: int,
    ) -> None:
        self._session.add(
            IdempotencyRecord(
                user_id=actor_id,
                project_id=resource.project_id,
                route=route,
                key=key.value,
                resource_id=resource.id,
                operation_id=operation_id,
                requested_ttl_seconds=requested_ttl_seconds,
                created_at=resource.created_at,
            )
        )
        await self._session.flush()

    async def lock_admission(
        self,
        *,
        project_id: UUID,
        resource: DomainResource,
    ) -> ResourceAdmission:
        """Lock and return project, environment, and capacity facts for domain admission."""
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
            raise DatabaseFailure(details={"operation": "read_database_time"})
        accepted_at = accepted_at.astimezone(UTC)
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

    @staticmethod
    def _current_operations() -> Subquery:
        is_ready = ResourceRow.status == ResourceStatus.READY.value
        is_deleted = ResourceRow.desired_state == "deleted"
        eligible = or_(
            and_(is_deleted, Operation.action == "delete"),
            and_(
                ~is_deleted,
                Operation.action == "provision",
                ResourceRow.status != ResourceStatus.READY.value,
            ),
            and_(~is_deleted, is_ready, Operation.action == "provision"),
            and_(~is_deleted, is_ready, Operation.action == "reconcile"),
        )
        return (
            select(
                ResourceRow.id.label("resource_id"),
                Operation.id.label("operation_id"),
                Operation.status.label("operation_status"),
                func.row_number()
                .over(
                    partition_by=ResourceRow.id,
                    order_by=case((Operation.action == "reconcile", 0), else_=1),
                )
                .label("rank"),
            )
            .join(
                Operation,
                and_(
                    Operation.resource_id == ResourceRow.id,
                    Operation.resource_generation == ResourceRow.generation,
                    eligible,
                ),
            )
            .subquery()
        )

    @staticmethod
    def _resource_result(
        row: ResourceRow, operation_id: UUID | None, operation_status: str | None
    ) -> GetResourceResult:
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
            current_operation=(
                None
                if operation_id is None or operation_status is None
                else ResourceOperationReference(id=operation_id, status=operation_status)
            ),
        )
