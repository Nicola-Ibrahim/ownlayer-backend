"""Durably request deletion for Backend-owned resources whose leases expired."""

from typing import ClassVar
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.interfaces.resources import ResourceRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import TransitionViolation
from hub.domain.resources.resource import DeletionReason
from ownlayer_contracts.resources import resource_operation


class ExpireResourceLeasesResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    deletion_operations_requested: int = Field(ge=0)


class ExpireResourceLeasesCommand(BaseModel, Command[ExpireResourceLeasesResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="resources.leases.expire", mode="internal"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")


@command_handler(ExpireResourceLeasesCommand)
class ExpireResourceLeasesHandler:
    def __init__(self, resources: ResourceRepository, outbox: TransactionalOutbox) -> None:
        self._resources = resources
        self._outbox = outbox

    async def execute(self, _: ExpireResourceLeasesCommand) -> ExpireResourceLeasesResult:
        requested = 0
        candidates = await self._resources.find_expired_resources(limit=100)
        for project_id, resource_id in candidates:
            resource = await self._resources.get_for_update(
                resource_id=resource_id, project_id=project_id
            )
            now = await self._resources.current_time()
            if not resource.lease_expired(now):
                continue
            existing = await self._resources.load_deletion_operation(
                resource_id=resource.id,
                resource_generation=resource.deletion_generation,
            )
            try:
                deleting, operation, enqueue = resource.request_deletion_operation(
                    existing,
                    operation_id=uuid4(),
                    now=now,
                    reason=DeletionReason.EXPIRED,
                )
            except TransitionViolation as error:
                raise HubApplicationError(
                    "resource_expiration_conflict", error.message, kind="conflict"
                ) from error
            if not enqueue:
                continue
            await self._resources.save_deletion(deleting, operation)
            await self._outbox.schedule(
                resource_operation(operation.id), available_at=operation.next_attempt_at
            )
            requested += 1
        return ExpireResourceLeasesResult(deletion_operations_requested=requested)
