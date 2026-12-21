"""Durable worker orchestration through queue/provider/guard interfaces."""

import asyncio
import re
from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager
from datetime import timedelta
from uuid import UUID, uuid4

from hub.application.interfaces.provisioning import (
    ComputeProvider,
    ComputeProvisioningJob,
    DatabaseCredentialGenerator,
    DatabaseProvider,
    DatabaseProvisioningJob,
    DeletionObservation,
    ProviderFailure,
    ProvisioningJob,
    ProvisioningQueue,
    ResourceProviderEndpoint,
)
from hub.domain.environments.instance import EnvironmentInstanceStatus
from hub.domain.errors import TransitionViolation
from hub.domain.resources.operation import OperationRetryPolicy, ResourceOperation
from hub.domain.resources.resource import DeletionReason, ResourceEndpoint, ResourceStatus
from hub.domain.resources.specification import DatabaseSpecification, VirtualMachineSpecification


class ResourceWorkerHandler:
    def __init__(
        self,
        queue: ProvisioningQueue,
        providers: Mapping[str, DatabaseProvider | ComputeProvider],
        guard: Callable[[UUID], AbstractAsyncContextManager[bool]],
        installation_id: UUID,
        retry_policy: OperationRetryPolicy,
        credential_generator: DatabaseCredentialGenerator,
    ) -> None:
        self.queue = queue
        self.providers = providers
        self.guard = guard
        self.installation_id = installation_id
        self.retry_policy = retry_policy
        self.credential_generator = credential_generator

    async def _heartbeat(self, job: ProvisioningJob) -> None:
        while True:
            await asyncio.sleep(5)
            candidate = await self.queue.operation_candidate(job)
            if candidate is None:
                return
            try:
                operation = candidate.operation.heartbeat(
                    token=job.claim_token,
                    now=candidate.observed_at,
                    duration=timedelta(seconds=30),
                )
            except TransitionViolation:
                return
            if not await self.queue.persist_heartbeat(
                job=job,
                expected=candidate,
                operation=operation,
            ):
                return

    async def claim_operation(self, operation_id: UUID | None = None) -> ProvisioningJob | None:
        for _ in range(3):
            if operation_id is None:
                candidate = await self.queue.claim_candidate(
                    operation_id=None,
                    action="delete",
                )
                if candidate is None:
                    candidate = await self.queue.claim_candidate(
                        operation_id=None,
                        action=None,
                    )
            else:
                candidate = await self.queue.claim_candidate(operation_id=operation_id)
            if candidate is None:
                return None
            now = candidate.observed_at
            resource = candidate.resource
            operation = candidate.operation
            if not operation.is_due(now):
                if operation_id is not None:
                    return None
                if operation.action != "delete":
                    continue
                candidate = await self.queue.claim_candidate(operation_id=None, action=None)
                if candidate is None:
                    return None
                now = candidate.observed_at
                resource = candidate.resource
                operation = candidate.operation
                if not operation.is_due(now):
                    continue

            reason = resource.operation_cancellation_reason(
                operation_generation=operation.resource_generation,
                now=now,
            )
            if operation.action != "delete" and reason is not None:
                cancelled = operation.cancel(
                    now,
                    provider_outcome_uncertain=False if operation.attempts == 0 else None,
                )
                resource, deletion, enqueue = resource.request_deletion_operation(
                    candidate.deletion_operation,
                    operation_id=uuid4(),
                    now=now,
                    reason=reason,
                )
                if await self.queue.persist_claim_transition(
                    expected=candidate,
                    operation=cancelled,
                    resource=resource,
                    deletion_operation_update=deletion,
                    retry_at=None,
                    deletion_enqueue_at=deletion.next_attempt_at if enqueue else None,
                ):
                    if operation_id is None:
                        continue
                    return None
                continue

            if operation.action != "delete" and now >= operation.deadline_at:
                expired = (
                    operation.expire_after_claim(now)
                    if operation.status == "running"
                    else operation.expire_before_execution(now)
                )
                updated_resource = resource
                deletion_update = None
                deletion_enqueue_at = None
                if operation.action == "provision":
                    resolution = resource.operation_failed(expired, error_code="deadline_exceeded")
                    updated_resource = resolution.resource
                    if resolution.request_deletion:
                        updated_resource, deletion_update, enqueue = (
                            updated_resource.request_deletion_operation(
                                candidate.deletion_operation,
                                operation_id=uuid4(),
                                now=now,
                                reason=DeletionReason.PROVISION_FAILED,
                            )
                        )
                        if enqueue:
                            deletion_enqueue_at = deletion_update.next_attempt_at
                if await self.queue.persist_claim_transition(
                    expected=candidate,
                    operation=expired,
                    resource=updated_resource,
                    deletion_operation_update=deletion_update,
                    retry_at=None,
                    deletion_enqueue_at=deletion_enqueue_at,
                ):
                    if operation_id is None:
                        continue
                    return None
                continue

            credentials = None
            credentials_to_store = None
            needs_database_credentials = isinstance(resource.specification, DatabaseSpecification)
            if operation.action != "delete" and needs_database_credentials:
                credentials = await self.queue.get_resource_credentials(resource.id)
            if operation.action != "delete" and needs_database_credentials and credentials is None:
                if operation.action == "provision" and operation.can_initialize_credentials(
                    resource_status=resource.status.value
                ):
                    credentials = self.credential_generator.generate()
                    credentials_to_store = credentials
                elif operation.action == "provision":
                    rejected = operation.reject_before_execution(
                        now=now, error_code="credential_missing"
                    )
                    compensating_deletion: ResourceOperation | None = None
                    deletion_enqueue_at = None
                    if operation.attempts == 0:
                        failed_resource = resource.reject_provisioning("credential_missing")
                    else:
                        resolution = resource.operation_failed(
                            rejected, error_code="credential_missing"
                        )
                        failed_resource = resolution.resource
                        if resolution.request_deletion:
                            failed_resource, compensating_deletion, enqueue = (
                                failed_resource.request_deletion_operation(
                                    candidate.deletion_operation,
                                    operation_id=uuid4(),
                                    now=now,
                                    reason=DeletionReason.PROVISION_FAILED,
                                )
                            )
                            if enqueue:
                                deletion_enqueue_at = compensating_deletion.next_attempt_at
                    if await self.queue.persist_claim_transition(
                        expected=candidate,
                        operation=rejected,
                        resource=failed_resource,
                        deletion_operation_update=compensating_deletion,
                        retry_at=None,
                        deletion_enqueue_at=deletion_enqueue_at,
                    ):
                        return None
                    continue
                else:
                    token = uuid4()
                    claimed = operation.claim(
                        token=token,
                        now=now,
                        duration=timedelta(seconds=30),
                    )
                    failed = claimed.fail(
                        token=token,
                        now=now,
                        error_code="credential_missing",
                        uncertain=False,
                        retry_policy=self.retry_policy,
                    )
                    retry_at = failed.next_attempt_at if failed.status == "pending" else None
                    if await self.queue.persist_claim_transition(
                        expected=candidate,
                        operation=failed,
                        resource=resource,
                        deletion_operation_update=None,
                        retry_at=retry_at,
                        deletion_enqueue_at=None,
                    ):
                        return None
                    continue

            claim_token = uuid4()
            claimed = operation.claim(
                token=claim_token,
                now=now,
                duration=timedelta(seconds=30),
            )
            updated_resource = (
                resource.start_provisioning() if operation.action == "provision" else resource
            )
            if not await self.queue.persist_claim(
                expected=candidate,
                operation=claimed,
                resource=updated_resource,
                credentials_to_store=credentials_to_store,
            ):
                continue
            return ProvisioningJob(
                operation.id,
                resource.id,
                resource.installation_id,
                operation.resource_generation,
                claim_token,
                operation.action,
                resource.specification.target_id,
                resource.specification,
                credentials,
            )
        return None

    async def process(self, operation_id: UUID | None = None) -> bool:
        job = await self.claim_operation(operation_id)
        if job is None:
            return False
        provider = self.providers.get(job.target_id)
        pulse = asyncio.create_task(self._heartbeat(job))
        try:
            async with self.guard(job.resource_id) as acquired:
                if not acquired:
                    raise ProviderFailure("resource_busy", True)
                if not await self.should_execute(job):
                    return True
                if provider is None:
                    raise ProviderFailure("target_unavailable", False)
                if isinstance(job.specification, DatabaseSpecification):
                    if not isinstance(provider, DatabaseProvider):
                        raise ProviderFailure("resource_provider_capability_mismatch", False)
                    database_job = DatabaseProvisioningJob.from_resource_job(job)
                    if job.action == "delete":
                        observation = await provider.delete(database_job)
                        await self.record_deleted(job, observation)
                    else:
                        # The database provider's idempotent ensure path also
                        # migrates legacy owned containers to the isolated
                        # resource network when reconciliation finds them.
                        endpoint = await provider.provision(database_job)
                        await self.record_ready(job, endpoint)
                elif isinstance(job.specification, VirtualMachineSpecification):
                    if not isinstance(provider, ComputeProvider):
                        raise ProviderFailure("resource_provider_capability_mismatch", False)
                    compute_job = ComputeProvisioningJob.from_resource_job(job)
                    if job.action == "delete":
                        observation = await provider.delete(compute_job)
                        await self.record_deleted(job, observation)
                    elif job.action == "reconcile":
                        observed_endpoint = await provider.inspect(compute_job)
                        if observed_endpoint is None:
                            raise ProviderFailure("resource_missing", False)
                        await self.record_ready(job, observed_endpoint)
                    else:
                        endpoint = await provider.provision(compute_job)
                        await self.record_ready(job, endpoint)
                else:
                    raise ProviderFailure("resource_specification_unsupported", False)
        except ProviderFailure as error:
            pulse.cancel()
            await asyncio.gather(pulse, return_exceptions=True)
            await self.record_failure(job, error)
        finally:
            pulse.cancel()
            await asyncio.gather(pulse, return_exceptions=True)
        return True

    async def record_failure(self, job: ProvisioningJob, failure: ProviderFailure) -> None:
        for _ in range(3):
            candidate = await self.queue.operation_candidate(job)
            if candidate is None:
                return
            now = candidate.observed_at
            operation = candidate.operation
            resource = candidate.resource
            deletion_update = None
            deletion_enqueue_at = None

            if resource.generation != job.generation:
                updated_operation = operation.cancel(now)
            else:
                code = (
                    failure.code
                    if re.fullmatch(r"[a-z_]{1,80}", failure.code)
                    else "provider_failure"
                )
                updated_operation = operation.fail(
                    token=job.claim_token,
                    now=now,
                    error_code=code,
                    uncertain=failure.uncertain,
                    retry_policy=self.retry_policy,
                )
                resolution = resource.operation_failed(updated_operation, error_code=code)
                resource = resolution.resource
                if resolution.request_deletion:
                    resource, deletion_update, enqueue = resource.request_deletion_operation(
                        candidate.deletion_operation,
                        operation_id=uuid4(),
                        now=now,
                        reason=DeletionReason.PROVISION_FAILED,
                    )
                    if enqueue:
                        deletion_enqueue_at = deletion_update.next_attempt_at

            retry_at = (
                updated_operation.next_attempt_at if updated_operation.status == "pending" else None
            )
            if await self.queue.persist_failure(
                job=job,
                expected=candidate,
                operation=updated_operation,
                resource=resource,
                deletion_operation_update=deletion_update,
                retry_at=retry_at,
                deletion_enqueue_at=deletion_enqueue_at,
            ):
                return

    async def should_execute(self, job: ProvisioningJob) -> bool:
        for _ in range(3):
            candidate = await self.queue.operation_candidate(job)
            if candidate is None:
                return False
            resource = candidate.resource
            reason = resource.operation_cancellation_reason(
                operation_generation=job.generation,
                now=candidate.observed_at,
            )
            if job.action != "delete" and reason is not None:
                cancelled = candidate.operation.cancel(
                    candidate.observed_at,
                    provider_outcome_uncertain=False,
                )
                deleting, deletion, enqueue = resource.request_deletion_operation(
                    candidate.deletion_operation,
                    operation_id=uuid4(),
                    now=candidate.observed_at,
                    reason=reason,
                )
                if await self.queue.persist_cancellation(
                    job=job,
                    expected=candidate,
                    operation=cancelled,
                    resource=deleting,
                    deletion_operation_update=deletion,
                    enqueue_at=deletion.next_attempt_at if enqueue else None,
                ):
                    return False
                continue
            if resource.generation == job.generation:
                return True
            return False
        return False

    async def record_ready(self, job: ProvisioningJob, endpoint: ResourceProviderEndpoint) -> None:
        for _ in range(3):
            candidate = await self.queue.operation_candidate(job)
            if candidate is None:
                return
            resource = candidate.resource
            now = candidate.observed_at
            reason = resource.operation_cancellation_reason(
                operation_generation=job.generation,
                now=now,
            )
            if reason is not None:
                cancelled = candidate.operation.cancel(
                    now,
                    provider_outcome_uncertain=False,
                )
                deleting, deletion, enqueue = resource.request_deletion_operation(
                    candidate.deletion_operation,
                    operation_id=uuid4(),
                    now=now,
                    reason=reason,
                )
                if await self.queue.persist_cancellation(
                    job=job,
                    expected=candidate,
                    operation=cancelled,
                    resource=deleting,
                    deletion_operation_update=deletion,
                    enqueue_at=deletion.next_attempt_at if enqueue else None,
                ):
                    return
                continue

            observed = ResourceEndpoint(endpoint.host, endpoint.port)
            if job.action == "reconcile":
                updated_resource = resource.record_reconciliation(
                    observed, provider_id=endpoint.provider_id
                )
            else:
                updated_resource = resource.confirm_provisioning(
                    observed, provider_id=endpoint.provider_id
                )
            completed = candidate.operation.complete(token=job.claim_token, now=now)
            expected_environments = await self.queue.environment_readiness_candidates(resource)
            environments = tuple(
                environment.confirm_resource_ready(
                    generation=environment.generation,
                    resource_id=resource.id,
                    project_id=resource.project_id,
                    environment_id=environment.id,
                    now=now,
                )
                for environment in expected_environments
                if resource.id not in environment.ready_resource_ids
                and environment.status
                in {
                    EnvironmentInstanceStatus.REQUESTED,
                    EnvironmentInstanceStatus.BUILDING,
                    EnvironmentInstanceStatus.PREPARING,
                }
            )
            preview_handoffs = tuple(
                (environment.id, environment.build_id)
                for environment in environments
                if environment.preview_deployment_is_ready and environment.build_id is not None
            )
            if await self.queue.persist_ready(
                job=job,
                expected=candidate,
                operation=completed,
                resource=updated_resource,
                expected_environments=expected_environments,
                environments=environments,
                preview_handoffs=preview_handoffs,
            ):
                return

    async def record_deleted(self, job: ProvisioningJob, observation: DeletionObservation) -> None:
        for _ in range(3):
            candidate = await self.queue.deletion_candidate(job)
            if candidate is None or candidate.resource.generation != job.generation:
                return
            now = candidate.observed_at
            cancelled = tuple(
                operation.cancel(
                    now,
                    provider_outcome_uncertain=(
                        False if observation.observed_owned_object else None
                    ),
                )
                if operation.status == "pending" or operation.status == "running"
                else operation.resolve_provider_uncertainty(now)
                for operation in candidate.provisioning_operations
                if operation.status == "pending"
                or operation.status == "running"
                or (
                    observation.absent
                    and observation.observed_owned_object
                    and operation.provider_outcome_uncertain
                    and operation.status in {"failed", "cancelled"}
                )
            )
            cancelled_by_id = {operation.id: operation for operation in cancelled}
            uncertain = any(
                cancelled_by_id.get(operation.id, operation).provider_outcome_uncertain
                for operation in candidate.provisioning_operations
            )
            resolution = candidate.operation.resolve_deletion(
                token=job.claim_token,
                now=now,
                provider_absent=observation.absent,
                outstanding_provider_operation=uncertain,
            )
            if resolution.confirmed:
                resource = candidate.resource.confirm_deletion(
                    now=now,
                    provider_absent=observation.absent,
                    outstanding_provider_operations=uncertain,
                )
                retry_at = None
                release_reservation = resource.status is ResourceStatus.DELETED
                delete_resource_credentials = release_reservation
                environments = tuple(
                    instance.confirm_resource_cleanup(
                        generation=instance.generation,
                        resource_id=resource.id,
                        project_id=resource.project_id,
                        environment_id=instance.id,
                        absent=True,
                        now=now,
                    )
                    for instance in candidate.environments
                    if resource.id in instance.pending_resource_cleanup_ids
                )
            else:
                assert resolution.error_code is not None
                resource = candidate.resource.record_cleanup_failure(resolution.error_code)
                retry_at = resolution.operation.next_attempt_at
                release_reservation = False
                delete_resource_credentials = False
                environments = ()
            if await self.queue.persist_deletion(
                job=job,
                expected=candidate,
                operation=resolution.operation,
                resource=resource,
                cancelled_operations=cancelled,
                retry_at=retry_at,
                release_reservation=release_reservation,
                delete_resource_credentials=delete_resource_credentials,
                environments=environments,
            ):
                return

    async def tick(self) -> bool:
        """Claim any due operation; retained for recovery and focused tests."""
        return await self.process()

    async def reconcile(self) -> None:
        """Observe managed provider objects, then reconcile them against the ledger."""
        for target_id, provider in self.providers.items():
            provider_resource_ids = await provider.discover(self.installation_id)
            await self.queue.record_provider_orphans(provider_resource_ids)
            for candidate in await self.queue.reconciliation_candidates(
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
                await self.queue.persist_reconciliation(
                    expected=candidate,
                    resource=resource,
                    deletion_operation_update=deletion_update,
                    deletion_enqueue=deletion_enqueue,
                    reconciliation_operation_update=reconciliation_update,
                    reconciliation_enqueue=reconciliation_enqueue,
                )

    async def expire_resources(self) -> int:
        """Apply lease expiry through Resource behavior and persist each transition."""
        expired = 0
        for candidate in await self.queue.find_expired_resources():
            resource = candidate.resource
            if not resource.lease_expired(candidate.observed_at):
                continue
            deleting, operation, enqueue = resource.request_deletion_operation(
                candidate.deletion_operation,
                operation_id=uuid4(),
                now=candidate.observed_at,
                reason=DeletionReason.EXPIRED,
            )
            if await self.queue.schedule_deletion(
                expected_revision=resource.revision,
                expected_operation=candidate.deletion_operation,
                resource=deleting,
                operation=operation,
                enqueue=enqueue,
            ):
                expired += 1
        return expired
