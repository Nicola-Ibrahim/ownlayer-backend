"""Apply Worker provider outcomes to Backend-owned resource business state."""

from datetime import datetime
from typing import ClassVar
from uuid import uuid4

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.interfaces.resources import ResourceRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import TransitionViolation
from hub.domain.resources.operation import ResourceOperation
from hub.domain.resources.resource import DeletionReason, Resource, ResourceEndpoint
from ownlayer_contracts.resources import ResourceExecutionResultMessage, resource_operation


class ResourceOperationApplied(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    applied: bool


class CompleteResourceOperationCommand(BaseModel, Command[ResourceOperationApplied]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="resources.operation.complete", mode="internal"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    message: ResourceExecutionResultMessage


@command_handler(CompleteResourceOperationCommand)
class CompleteResourceOperationHandler:
    def __init__(self, resources: ResourceRepository, outbox: TransactionalOutbox) -> None:
        self._resources = resources
        self._outbox = outbox

    async def execute(self, command: CompleteResourceOperationCommand) -> ResourceOperationApplied:
        message = command.message
        facts = await self._resources.get_execution_for_update(message.operation_id)
        if facts is None:
            raise HubApplicationError(
                "resource_operation_not_found",
                "Resource operation is unavailable",
                kind="not_found",
            )
        resource, operation = facts.resource, facts.operation
        if (operation.resource_id, operation.action) != (message.resource_id, message.action):
            raise HubApplicationError(
                "resource_result_mismatch",
                "Resource result does not match its operation",
                kind="invalid",
            )
        if operation.status not in {"pending", "running"}:
            return ResourceOperationApplied(applied=False)
        expected_generation = (
            resource.generation if operation.action != "delete" else resource.deletion_generation
        )
        if operation.resource_generation != expected_generation:
            return ResourceOperationApplied(applied=False)

        now = await self._resources.current_time()
        if message.outcome == "succeeded":
            if operation.action == "delete":
                await self._complete_deletion(resource, operation, message, now)
                return ResourceOperationApplied(applied=True)
            reason = resource.operation_cancellation_reason(
                operation_generation=operation.resource_generation,
                now=now,
            )
            if reason is not None:
                await self._cancel_and_delete(resource, operation, reason, now)
                return ResourceOperationApplied(applied=True)
            endpoint = message.endpoint
            assert endpoint is not None
            observed_endpoint = ResourceEndpoint(endpoint.host, endpoint.port)
            if operation.action == "reconcile":
                updated_resource = resource.record_reconciliation(
                    observed_endpoint, provider_id=endpoint.provider_id
                )
            else:
                provisioning = resource.start_provisioning()
                updated_resource = provisioning.confirm_provisioning(
                    observed_endpoint, provider_id=endpoint.provider_id
                )
            completed = operation.complete_from_worker(now=now, attempt=message.attempt)
            await self._resources.save_execution_result(updated_resource, completed)
            return ResourceOperationApplied(applied=True)

        error_code = message.error_code
        assert error_code is not None
        failed = operation.fail_from_worker(
            now=now,
            attempt=message.attempt,
            error_code=error_code,
            uncertain=message.outcome == "uncertain",
        )
        if operation.action == "delete":
            updated_resource = resource.record_cleanup_failure(error_code)
            await self._resources.save_execution_result(updated_resource, failed)
            return ResourceOperationApplied(applied=True)
        resolution = resource.operation_failed(failed, error_code=error_code)
        if not resolution.request_deletion:
            await self._resources.save_execution_result(resolution.resource, failed)
            return ResourceOperationApplied(applied=True)
        deleting, deletion, enqueue = resolution.resource.request_deletion_operation(
            await self._resources.load_deletion_operation(
                resource_id=resource.id,
                resource_generation=resolution.resource.deletion_generation,
            ),
            operation_id=uuid4(),
            now=now,
            reason=DeletionReason.PROVISION_FAILED,
        )
        await self._resources.save_execution_result(deleting, failed)
        await self._resources.save_deletion(deleting, deletion)
        if enqueue:
            await self._outbox.schedule(
                resource_operation(deletion.id), available_at=deletion.next_attempt_at
            )
        return ResourceOperationApplied(applied=True)

    async def _complete_deletion(
        self,
        resource: Resource,
        operation: ResourceOperation,
        message: ResourceExecutionResultMessage,
        now: datetime,
    ) -> None:
        try:
            deleted = resource.confirm_deletion(
                now=now,
                provider_absent=message.provider_absent is True,
                outstanding_provider_operations=message.outstanding_provider_operations,
            )
        except TransitionViolation as error:
            raise HubApplicationError(
                "resource_deletion_observation_invalid",
                error.message,
                kind="conflict",
            ) from error
        completed = operation.complete_from_worker(now=now, attempt=message.attempt)
        await self._resources.save_execution_result(deleted, completed)
        await self._resources.release_capacity(deleted.id, at=now)
        await self._resources.remove_connection(deleted.id)

    async def _cancel_and_delete(
        self,
        resource: Resource,
        operation: ResourceOperation,
        reason: DeletionReason,
        now: datetime,
    ) -> None:
        existing = await self._resources.load_deletion_operation(
            resource_id=resource.id,
            resource_generation=resource.deletion_generation,
        )
        deleting, deletion, enqueue = resource.request_deletion_operation(
            existing,
            operation_id=uuid4(),
            now=now,
            reason=reason,
        )
        cancelled: ResourceOperation = operation.cancel(
            now,
            provider_outcome_uncertain=False,
        )
        await self._resources.save_execution_result(deleting, cancelled)
        await self._resources.save_deletion(deleting, deletion)
        if enqueue:
            await self._outbox.schedule(
                resource_operation(deletion.id), available_at=deletion.next_attempt_at
            )
