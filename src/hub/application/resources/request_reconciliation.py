"""Accept bounded provider inspections for Backend-owned ready resources."""

from typing import ClassVar
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.interfaces.resources import ResourceRepository
from hub.domain.resources.resource import ResourceStatus
from ownlayer_contracts.resources import (
    ResourceReconciliationRequest,
    resource_operation,
)


class RequestResourceReconciliationResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    operations_requested: int = Field(ge=0)


class RequestResourceReconciliationCommand(BaseModel, Command[RequestResourceReconciliationResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="resources.provider.reconcile", mode="internal"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    request: ResourceReconciliationRequest


@command_handler(RequestResourceReconciliationCommand)
class RequestResourceReconciliationHandler:
    def __init__(self, resources: ResourceRepository, outbox: TransactionalOutbox) -> None:
        self._resources = resources
        self._outbox = outbox

    async def execute(
        self, command: RequestResourceReconciliationCommand
    ) -> RequestResourceReconciliationResult:
        requested = 0
        candidates = await self._resources.find_reconciliation_candidates(
            observations=command.request.observations, limit=100
        )
        observations = {
            item.target_id: frozenset(item.resource_ids) for item in command.request.observations
        }
        for project_id, resource_id in candidates:
            resource = await self._resources.get_for_update(
                resource_id=resource_id, project_id=project_id
            )
            now = await self._resources.current_time()
            if resource.status is ResourceStatus.READY and resource.lease_expired(now):
                continue
            provider_present = resource.id in observations.get(
                resource.specification.target_id, frozenset()
            )
            if resource.status is ResourceStatus.DELETED and provider_present:
                reopened = resource.reopen_cleanup()
                existing_deletion = await self._resources.load_deletion_operation(
                    resource_id=reopened.id,
                    resource_generation=reopened.deletion_generation,
                )
                deleting, deletion, enqueue = reopened.request_deletion_operation(
                    existing_deletion,
                    operation_id=uuid4(),
                    now=now,
                )
                if enqueue:
                    await self._resources.save_deletion(deleting, deletion)
                    await self._outbox.schedule(
                        resource_operation(deletion.id), available_at=deletion.next_attempt_at
                    )
                    requested += 1
                continue
            if provider_present:
                continue
            existing = await self._resources.load_reconciliation_operation(
                resource_id=resource.id, resource_generation=resource.generation
            )
            operation = resource.request_reconciliation(existing, operation_id=uuid4(), now=now)
            if operation is None:
                continue
            await self._resources.save_reconciliation(resource, operation)
            await self._outbox.schedule(
                resource_operation(operation.id), available_at=operation.next_attempt_at
            )
            requested += 1
        return RequestResourceReconciliationResult(operations_requested=requested)
