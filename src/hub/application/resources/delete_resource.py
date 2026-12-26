from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.interfaces.resources import ResourceRepository
from hub.application.messages.resources import ResourceOperationRequested
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import TransitionViolation
from hub.domain.resources.operation import OperationStatus
from shared.mediator import AuthorizationMetadata, Command, command_handler


class ResourceDeletionRequested(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    resource_id: UUID
    operation_id: UUID
    status: OperationStatus
    replayed: bool = False


class DeleteResourceCommand(BaseModel, Command[ResourceDeletionRequested]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="resources.delete", resource="resource"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    resource_id: UUID


@command_handler(DeleteResourceCommand)
class DeleteResourceHandler:
    def __init__(self, repository: ResourceRepository, outbox: TransactionalOutbox) -> None:
        self.repository = repository
        self.outbox = outbox

    async def execute(self, command: DeleteResourceCommand) -> ResourceDeletionRequested:
        resource = await self.repository.get_for_update(
            resource_id=command.resource_id, project_id=command.project_id
        )
        now = await self.repository.current_time()
        existing = await self.repository.load_deletion_operation(
            resource_id=resource.id,
            resource_generation=resource.deletion_generation,
        )
        try:
            deleting, operation, enqueue = resource.request_deletion_operation(
                existing,
                operation_id=uuid4(),
                now=now,
            )
        except TransitionViolation as error:
            raise HubApplicationError(
                "invalid_resource_transition", error.message, kind="conflict"
            ) from error
        if not enqueue:
            return ResourceDeletionRequested(
                resource_id=deleting.id,
                operation_id=operation.id,
                status=operation.status,
                replayed=True,
            )
        await self.repository.save_deletion(deleting, operation)
        await self.outbox.schedule(
            ResourceOperationRequested(operation.id), available_at=operation.next_attempt_at
        )
        return ResourceDeletionRequested(
            resource_id=deleting.id,
            operation_id=operation.id,
            status=operation.status,
        )
