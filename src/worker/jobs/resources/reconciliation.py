"""Reconcile configured provider objects with durable resource state."""

from collections.abc import Mapping
from uuid import UUID, uuid4

from hub.domain.resources.operation import ResourceOperation
from hub.domain.resources.resource import DeletionReason
from worker.jobs.resources.contracts import (
    ComputeProvider,
    DatabaseProvider,
    ResourceExecutionRepository,
)


class ReconcileResourceProvidersJob:
    def __init__(
        self,
        repository: ResourceExecutionRepository,
        providers: Mapping[str, DatabaseProvider | ComputeProvider],
        installation_id: UUID,
    ) -> None:
        self._repository = repository
        self._providers = providers
        self._installation_id = installation_id

    async def execute(self) -> None:
        for target_id, provider in self._providers.items():
            provider_resource_ids = await provider.discover(self._installation_id)
            await self._repository.record_provider_orphans(provider_resource_ids)
            for candidate in await self._repository.reconciliation_candidates(
                target_id=target_id,
                resource_ids=provider_resource_ids,
            ):
                resource = candidate.resource.reopen_cleanup()
                deletion_update: ResourceOperation | None = None
                deletion_enqueue = False
                reconciliation_update: ResourceOperation | None = None
                reconciliation_enqueue = False
                if candidate.provider_present and resource != candidate.resource:
                    resource, deletion_update, deletion_enqueue = (
                        resource.request_deletion_operation(
                            (
                                candidate.deletion_operation
                                if candidate.deletion_operation is not None
                                and candidate.deletion_operation.resource_generation
                                == resource.generation
                                else None
                            ),
                            operation_id=uuid4(),
                            now=candidate.observed_at,
                            reason=DeletionReason.REQUESTED,
                        )
                    )
                elif resource.can_reconcile:
                    reconciliation_update = resource.request_reconciliation(
                        candidate.reconciliation_operation,
                        operation_id=uuid4(),
                        now=candidate.observed_at,
                    )
                    reconciliation_enqueue = reconciliation_update is not None
                if resource == candidate.resource and reconciliation_update is None:
                    continue
                await self._repository.persist_reconciliation(
                    expected=candidate,
                    resource=resource,
                    deletion_operation_update=deletion_update,
                    deletion_enqueue=deletion_enqueue,
                    reconciliation_operation_update=reconciliation_update,
                    reconciliation_enqueue=reconciliation_enqueue,
                )
