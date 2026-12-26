"""Read-only resource and operation projections."""

from uuid import UUID

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.selectable import Subquery

from hub.application.interfaces.resources import ResourceConnectionSecret
from hub.application.resources.get_resource import GetResourceResult, ResourceOperationReference
from hub.application.resources.get_resource_operation import GetResourceOperationResult
from hub.application.resources.list_resources import ListResourcesResult
from hub.application.resources.reader import ResourceReader
from hub.application.shared.errors import ledger_unavailable, resource_not_found
from hub.domain.resources.resource import ResourceStatus
from hub.infra.persistence.models.resources import Operation, ResourceSecret
from hub.infra.persistence.models.resources import Resource as ResourceRow


class SQLAlchemyResourceReader(ResourceReader):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def has_active_resources_for_environment(
        self, *, project_id: UUID, environment_id: UUID
    ) -> bool:
        try:
            resource_id = await self._session.scalar(
                select(ResourceRow.id)
                .where(
                    ResourceRow.project_id == project_id,
                    ResourceRow.environment_id == environment_id,
                    ResourceRow.status != "deleted",
                )
                .limit(1)
            )
            return resource_id is not None
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def list_resources(
        self,
        project_id: UUID,
        after: UUID | None,
        limit: int,
        *,
        status: ResourceStatus | None = None,
    ) -> ListResourcesResult:
        try:
            operation = self._current_operations()
            statement = select(
                ResourceRow,
                operation.c.operation_id,
                operation.c.operation_status,
            ).outerjoin(
                operation,
                and_(
                    operation.c.resource_id == ResourceRow.id,
                    operation.c.rank == 1,
                ),
            )
            statement = statement.where(ResourceRow.project_id == project_id)
            if after is not None:
                statement = statement.where(ResourceRow.id > after)
            if status is not None:
                statement = statement.where(ResourceRow.status == status.value)
            rows = (
                await self._session.execute(statement.order_by(ResourceRow.id).limit(limit))
            ).all()
            return ListResourcesResult(
                items=tuple(
                    self._resource_result(row, operation_id, operation_status)
                    for row, operation_id, operation_status in rows
                )
            )
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def find_resource(
        self, resource_id: UUID, *, project_id: UUID
    ) -> GetResourceResult | None:
        try:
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
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def find_operation(
        self, operation_id: UUID, *, project_id: UUID
    ) -> GetResourceOperationResult | None:
        try:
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
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def connection(
        self, *, project_id: UUID, resource_id: UUID
    ) -> ResourceConnectionSecret | None:
        try:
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
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    @staticmethod
    def _current_operations() -> Subquery:
        is_ready = ResourceRow.status == "ready"
        is_deleted = ResourceRow.desired_state == "deleted"
        eligible = or_(
            and_(is_deleted, Operation.action == "delete"),
            and_(
                ~is_deleted,
                Operation.action == "provision",
                ResourceRow.status != "ready",
            ),
            and_(
                ~is_deleted,
                is_ready,
                Operation.action == "provision",
            ),
            and_(
                ~is_deleted,
                is_ready,
                Operation.action == "reconcile",
            ),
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
