"""Read-only resource and operation projections."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from hub.application.interfaces.resources import ResourceConnectionSecret
from hub.application.resources.get_resource import GetResourceResult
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
            statement = select(ResourceRow).where(ResourceRow.project_id == project_id)
            if after is not None:
                statement = statement.where(ResourceRow.id > after)
            if status is not None:
                statement = statement.where(ResourceRow.status == status.value)
            rows = await self._session.scalars(statement.order_by(ResourceRow.id).limit(limit))
            return ListResourcesResult(items=tuple(self._resource_result(row) for row in rows))
        except SQLAlchemyError as error:
            raise ledger_unavailable() from error

    async def find_resource(
        self, resource_id: UUID, *, project_id: UUID
    ) -> GetResourceResult | None:
        try:
            row = await self._session.scalar(
                select(ResourceRow).where(
                    ResourceRow.id == resource_id, ResourceRow.project_id == project_id
                )
            )
            return None if row is None else self._resource_result(row)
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
    def _resource_result(row: ResourceRow) -> GetResourceResult:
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
