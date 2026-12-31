"""Aggregate persistence for resource requests and lifecycle transitions."""

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.selectable import Subquery

from hub.application.interfaces.resources import (
    ResourceConnectionSecret,
    ResourceExecutionFacts,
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
from hub.domain.resources.resource import Resource, ResourceStatus
from hub.infra.persistence.projects.models import ProjectEnvironmentRow, ProjectRow
from hub.infra.persistence.resources.mapping import (
    apply_resource_operation,
    apply_resource_state,
    operation_row_from_state,
    resource_from_row,
    resource_operation_from_row,
    resource_row_from_state,
)
from hub.infra.persistence.resources.models import (
    IdempotencyRecordRow,
    QuotaBudgetRow,
    ReservationRow,
    ResourceOperationRow,
    ResourceRow,
    ResourceSecretRow,
)
from ownlayer_contracts.resources import ProviderResourceObservation
from shared.db.database_time import database_now


class SQLAlchemyResourceRepository(ResourceRepository):
    """Persist resource state and its coordinated admission records."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._locked_resources: dict[UUID, ResourceRow] = {}
        self._locked_operations: dict[UUID, ResourceOperationRow] = {}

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
            select(ResourceOperationRow)
            .join(ResourceRow, ResourceRow.id == ResourceOperationRow.resource_id)
            .where(ResourceOperationRow.id == operation_id, ResourceRow.project_id == project_id)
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

    async def find_execution(self, operation_id: UUID) -> ResourceExecutionFacts | None:
        operation = await self._session.scalar(
            select(ResourceOperationRow)
            .where(ResourceOperationRow.id == operation_id)
            .with_for_update(read=True)
        )
        if operation is None:
            return None
        resource = await self._session.scalar(
            select(ResourceRow)
            .where(ResourceRow.id == operation.resource_id)
            .with_for_update(read=True)
        )
        if resource is None:
            return None
        state = resource_from_row(resource)
        operation_state = resource_operation_from_row(operation)
        if operation_state.resource_id != state.id:
            return None
        return ResourceExecutionFacts(resource=state, operation=operation_state)

    async def get_execution_for_update(self, operation_id: UUID) -> ResourceExecutionFacts | None:
        operation = await self._session.scalar(
            select(ResourceOperationRow)
            .where(ResourceOperationRow.id == operation_id)
            .with_for_update()
        )
        if operation is None:
            return None
        resource = await self._session.scalar(
            select(ResourceRow).where(ResourceRow.id == operation.resource_id).with_for_update()
        )
        if resource is None:
            return None
        state = resource_from_row(resource)
        operation_state = resource_operation_from_row(operation)
        if operation_state.resource_id != state.id:
            return None
        self._locked_resources[state.id] = resource
        self._locked_operations[operation_state.id] = operation
        return ResourceExecutionFacts(resource=state, operation=operation_state)

    async def save_execution_result(
        self, resource_state: Resource, operation_state: ResourceOperation
    ) -> None:
        resource = self._locked_resources.get(resource_state.id)
        operation = self._locked_operations.get(operation_state.id)
        if (
            resource is None
            or operation is None
            or resource.id != operation.resource_id
            or operation_state.resource_id != resource_state.id
        ):
            raise resource_not_found()
        apply_resource_state(resource, resource_state)
        apply_resource_operation(operation, operation_state)

    async def release_capacity(self, resource_id: UUID, *, at: datetime) -> None:
        reservation = await self._session.get(ReservationRow, resource_id, with_for_update=True)
        if reservation is not None and reservation.released_at is None:
            reservation.released_at = at

    async def remove_connection(self, resource_id: UUID) -> None:
        secret = await self._session.get(ResourceSecretRow, resource_id, with_for_update=True)
        if secret is not None:
            await self._session.delete(secret)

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
        secret = await self._session.get(ResourceSecretRow, resource.id)
        if secret is None:
            return None
        return ResourceConnectionSecret(
            resource_id=resource.id,
            ciphertext=secret.ciphertext,
            key_id=secret.key_id,
        )

    async def store_connection(self, secret: ResourceConnectionSecret) -> None:
        resource = self._locked_resources.get(secret.resource_id)
        if resource is None:
            resource = await self._session.get(ResourceRow, secret.resource_id)
        if resource is None:
            raise resource_not_found()
        if await self._session.get(ResourceSecretRow, secret.resource_id) is not None:
            raise ValueError("Resource database credentials are already stored")
        self._session.add(
            ResourceSecretRow(
                resource_id=secret.resource_id,
                ciphertext=secret.ciphertext,
                key_id=secret.key_id,
            )
        )
        await self._session.flush()

    async def initialize_project_quota(self, project_id: UUID, capacity: Capacity) -> None:
        budget = await self._session.get(QuotaBudgetRow, ("project", str(project_id)))
        if budget is None:
            self._session.add(
                QuotaBudgetRow(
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
        await self._session.execute(statement)
        await self._session.flush()

    async def replay_request(
        self, *, project_id: UUID, actor_id: UUID, route: str, key: IdempotencyKey
    ) -> ResourceRequestReplay | None:
        prior = await self._session.scalar(
            select(IdempotencyRecordRow).where(
                IdempotencyRecordRow.user_id == actor_id,
                IdempotencyRecordRow.project_id == project_id,
                IdempotencyRecordRow.route == route,
                IdempotencyRecordRow.key == key.value,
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
        operation = await self._session.get(ResourceOperationRow, prior.operation_id)
        return ResourceRequestReplay(
            resource=resource_from_row(resource_row) if resource_row is not None else None,
            operation=(resource_operation_from_row(operation) if operation is not None else None),
            requested_ttl_seconds=prior.requested_ttl_seconds,
        )

    async def get_for_update(
        self, *, resource_id: UUID, project_id: UUID, shared_lock: bool = False
    ) -> Resource:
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
        return await database_now(self._session, clock="wall")

    async def find_expired_resources(self, *, limit: int) -> tuple[tuple[UUID, UUID], ...]:
        now = await self.current_time()
        rows = await self._session.execute(
            select(ResourceRow.project_id, ResourceRow.id)
            .where(
                ResourceRow.expires_at <= now,
                ResourceRow.status != ResourceStatus.DELETED.value,
            )
            .order_by(ResourceRow.expires_at, ResourceRow.id)
            .limit(max(1, min(limit, 500)))
        )
        return tuple((project_id, resource_id) for project_id, resource_id in rows)

    async def find_reconciliation_candidates(
        self,
        *,
        observations: tuple[ProviderResourceObservation, ...],
        limit: int,
    ) -> tuple[tuple[UUID, UUID], ...]:
        if not observations:
            return ()
        now = await self.current_time()
        last_reconciliation = (
            select(
                ResourceOperationRow.resource_id,
                ResourceOperationRow.resource_generation,
                func.max(ResourceOperationRow.completed_at).label("completed_at"),
            )
            .where(ResourceOperationRow.action == "reconcile")
            .group_by(
                ResourceOperationRow.resource_id,
                ResourceOperationRow.resource_generation,
            )
            .subquery()
        )
        active_reconciliation = (
            select(ResourceOperationRow.id)
            .where(
                ResourceOperationRow.resource_id == ResourceRow.id,
                ResourceOperationRow.resource_generation == ResourceRow.generation,
                ResourceOperationRow.action == "reconcile",
                ResourceOperationRow.status.in_(("pending", "running")),
            )
            .exists()
        )
        provider_state = or_(
            *(
                and_(
                    ResourceRow.target_id == item.target_id,
                    ResourceRow.status == ResourceStatus.DELETED.value,
                    ResourceRow.id.in_(item.resource_ids),
                )
                for item in observations
                if item.resource_ids
            ),
            *(
                and_(
                    ResourceRow.target_id == item.target_id,
                    ResourceRow.status == ResourceStatus.READY.value,
                    ResourceRow.id.not_in(item.resource_ids),
                )
                for item in observations
            ),
        )
        rows = await self._session.execute(
            select(
                ResourceRow.project_id,
                ResourceRow.id,
                last_reconciliation.c.completed_at,
            )
            .outerjoin(
                last_reconciliation,
                (last_reconciliation.c.resource_id == ResourceRow.id)
                & (last_reconciliation.c.resource_generation == ResourceRow.generation),
            )
            .where(
                provider_state,
                ~active_reconciliation,
                or_(
                    ResourceRow.status == ResourceStatus.DELETED.value,
                    last_reconciliation.c.completed_at.is_(None)
                    | (last_reconciliation.c.completed_at <= now - timedelta(minutes=5)),
                ),
            )
            .order_by(last_reconciliation.c.completed_at.asc().nulls_first(), ResourceRow.id)
            .limit(max(1, min(limit, 500)))
        )
        return tuple((project_id, resource_id) for project_id, resource_id, _ in rows)

    async def save_renewal(self, updated: Resource) -> None:
        resource = self._locked_resources.get(updated.id)
        if resource is None or resource.project_id != updated.project_id:
            raise resource_not_found()
        apply_resource_state(resource, updated)

    async def load_deletion_operation(
        self, *, resource_id: UUID, resource_generation: int
    ) -> ResourceOperation | None:
        row = await self._session.scalar(
            select(ResourceOperationRow)
            .where(
                ResourceOperationRow.resource_id == resource_id,
                ResourceOperationRow.resource_generation == resource_generation,
                ResourceOperationRow.action == "delete",
            )
            .with_for_update()
        )
        if row is None:
            return None
        self._locked_operations[row.id] = row
        return resource_operation_from_row(row)

    async def load_reconciliation_operation(
        self, *, resource_id: UUID, resource_generation: int
    ) -> ResourceOperation | None:
        row = await self._session.scalar(
            select(ResourceOperationRow)
            .where(
                ResourceOperationRow.resource_id == resource_id,
                ResourceOperationRow.resource_generation == resource_generation,
                ResourceOperationRow.action == "reconcile",
            )
            .with_for_update()
        )
        if row is None:
            return None
        self._locked_operations[row.id] = row
        return resource_operation_from_row(row)

    async def save_deletion(
        self,
        updated: Resource,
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

    async def save_reconciliation(
        self, resource_state: Resource, operation_state: ResourceOperation
    ) -> None:
        resource = self._locked_resources.get(resource_state.id)
        if resource is None or resource.project_id != resource_state.project_id:
            raise resource_not_found()
        apply_resource_state(resource, resource_state)
        operation = self._locked_operations.get(operation_state.id)
        if operation is None:
            operation = operation_row_from_state(
                operation_state, created_at=operation_state.next_attempt_at
            )
            self._session.add(operation)
        else:
            apply_resource_operation(operation, operation_state)
        await self._session.flush()

    async def add_resource(self, resource: Resource) -> None:
        self._session.add(resource_row_from_state(resource))
        await self._session.flush()

    async def add_operation(self, operation: ResourceOperation, *, created_at: datetime) -> None:
        self._session.add(operation_row_from_state(operation, created_at=created_at))
        await self._session.flush()

    async def reserve_capacity(self, resource: Resource) -> None:
        self._session.add(
            ReservationRow(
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
        resource: Resource,
        operation_id: UUID,
        route: str,
        key: IdempotencyKey,
        requested_ttl_seconds: int,
    ) -> None:
        self._session.add(
            IdempotencyRecordRow(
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
        resource: Resource,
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
        budgets: dict[tuple[str, str], QuotaBudgetRow | None] = {}
        for scope, scope_id in quota_keys:
            budget = await self._session.scalar(
                select(QuotaBudgetRow)
                .where(QuotaBudgetRow.scope == scope, QuotaBudgetRow.scope_id == scope_id)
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
                        func.coalesce(func.sum(ReservationRow.cpu_millis), 0),
                        func.coalesce(func.sum(ReservationRow.memory_bytes), 0),
                        func.coalesce(func.sum(ReservationRow.storage_bytes), 0),
                    )
                    .select_from(ReservationRow)
                    .join(ResourceRow, ResourceRow.id == ReservationRow.resource_id)
                    .where(ReservationRow.released_at.is_(None), *filters)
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
        accepted_at = await database_now(self._session, clock="wall")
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
            accepted_at=accepted_at,
        )

    @staticmethod
    def _current_operations() -> Subquery:
        is_ready = ResourceRow.status == ResourceStatus.READY.value
        is_deleted = ResourceRow.desired_state == "deleted"
        eligible = or_(
            and_(is_deleted, ResourceOperationRow.action == "delete"),
            and_(
                ~is_deleted,
                ResourceOperationRow.action == "provision",
                ResourceRow.status != ResourceStatus.READY.value,
            ),
            and_(~is_deleted, is_ready, ResourceOperationRow.action == "provision"),
            and_(~is_deleted, is_ready, ResourceOperationRow.action == "reconcile"),
        )
        return (
            select(
                ResourceRow.id.label("resource_id"),
                ResourceOperationRow.id.label("operation_id"),
                ResourceOperationRow.status.label("operation_status"),
                func.row_number()
                .over(
                    partition_by=ResourceRow.id,
                    order_by=case((ResourceOperationRow.action == "reconcile", 0), else_=1),
                )
                .label("rank"),
            )
            .join(
                ResourceOperationRow,
                and_(
                    ResourceOperationRow.resource_id == ResourceRow.id,
                    ResourceOperationRow.resource_generation == ResourceRow.generation,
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
