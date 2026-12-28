"""Turn expired resource leases into durable deletion operations."""

from uuid import uuid4

from hub.domain.resources.resource import DeletionReason
from worker.application.interfaces.provisioning import ProvisioningQueue


class ExpireResourceLeasesHandler:
    def __init__(self, queue: ProvisioningQueue) -> None:
        self._queue = queue

    async def execute(self) -> int:
        expired = 0
        for candidate in await self._queue.find_expired_resources():
            resource = candidate.resource
            if not resource.lease_expired(candidate.observed_at):
                continue
            deleting, operation, enqueue = resource.request_deletion_operation(
                candidate.deletion_operation,
                operation_id=uuid4(),
                now=candidate.observed_at,
                reason=DeletionReason.EXPIRED,
            )
            if await self._queue.schedule_deletion(
                expected_revision=resource.revision,
                expected_operation=candidate.deletion_operation,
                resource=deleting,
                operation=operation,
                enqueue=enqueue,
            ):
                expired += 1
        return expired
