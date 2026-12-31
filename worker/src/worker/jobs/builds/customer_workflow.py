"""Dispatch and observe customer-owned build workflows using Worker state."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from ownlayer_contracts.delivery import ImageBuildExecutionContextRequest
from worker.jobs.builds.contracts import (
    CustomerWorkflowImageBuildProvider,
    ExternalImageBuildObservation,
    ExternalImageBuildProviderFailure,
    ImageBuildExecutionContextReader,
    ImageBuildProviderInput,
)
from worker.jobs.builds.execution_contracts import (
    ImageBuildExecutionLease,
    WorkerImageBuildExecutionRepository,
)

_POLL_INTERVAL = timedelta(seconds=15)
_RUN_VISIBILITY_TIMEOUT = timedelta(minutes=10)


class CustomerWorkflowImageBuildJob:
    def __init__(
        self,
        repository: WorkerImageBuildExecutionRepository,
        provider: CustomerWorkflowImageBuildProvider,
        context_reader: ImageBuildExecutionContextReader | None,
    ) -> None:
        self._repository = repository
        self._provider = provider
        self._context_reader = context_reader

    async def execute(
        self,
        *,
        build_id: UUID,
        generation: int,
        version: int | None = None,
        attempt: int = 1,
    ) -> bool:
        if self._context_reader is None:
            return False
        context = await self._context_reader.load(
            ImageBuildExecutionContextRequest(build_id=build_id, generation=generation)
        )
        if (
            context.execution_strategy != "customer_github_actions"
            or context.status == "cancelled"
            or (version is not None and context.version != version)
            or await self._repository.accept(context) is not True
        ):
            return False
        lease = await self._repository.claim(
            build_id=build_id,
            generation=generation,
            attempt=attempt,
            execution_strategy="customer_github_actions",
        )
        if lease is None:
            return False
        provider_input = ImageBuildProviderInput.from_context(context).model_copy(
            update={
                "external_workflow_run_id": lease.workflow_run_id,
                "started_at": lease.started_at,
            }
        )
        if not lease.workflow_dispatch_started:
            try:
                run_id = await self._provider.dispatch(provider_input)
            except ExternalImageBuildProviderFailure as error:
                if not error.side_effect_may_have_started and not error.retryable:
                    return await self._finish_failure(lease, error.code)
                if not error.side_effect_may_have_started:
                    return await self._finish_failure(lease, error.code, retryable=True)
                return await self._defer(lease, None, dispatch_started=True)
            return await self._defer(lease, run_id, dispatch_started=True)

        try:
            observation = await self._provider.observe(provider_input)
        except ExternalImageBuildProviderFailure as error:
            if not error.retryable:
                return await self._finish_failure(
                    lease, error.code, workflow_run_id=lease.workflow_run_id
                )
            if datetime.now(UTC) - lease.started_at >= _RUN_VISIBILITY_TIMEOUT:
                return await self._finish_failure(
                    lease,
                    "workflow_run_unavailable",
                    workflow_run_id=lease.workflow_run_id,
                )
            return await self._defer(lease, lease.workflow_run_id, dispatch_started=True)
        return await self._apply_observation(lease, observation)

    async def _apply_observation(
        self,
        lease: ImageBuildExecutionLease,
        observation: ExternalImageBuildObservation,
    ) -> bool:
        if observation.status == "succeeded":
            assert observation.image_digest is not None
            assert observation.image_repository is not None
            return await self._repository.finish(
                lease,
                outcome="succeeded",
                image_registry="ghcr.io",
                image_repository=observation.image_repository,
                image_digest=observation.image_digest,
                external_workflow_run_id=observation.run_id,
            )
        if observation.status == "failed":
            return await self._finish_failure(
                lease, "workflow_failed", workflow_run_id=observation.run_id
            )
        if (
            observation.status == "not_found"
            and datetime.now(UTC) - lease.started_at >= _RUN_VISIBILITY_TIMEOUT
        ):
            return await self._finish_failure(lease, "workflow_run_not_observed")
        return await self._defer(lease, observation.run_id, dispatch_started=True)

    async def _defer(
        self,
        lease: ImageBuildExecutionLease,
        run_id: str | None,
        *,
        dispatch_started: bool,
        cancellation_requested: bool = False,
    ) -> bool:
        return await self._repository.defer_customer_observation(
            lease,
            workflow_run_id=run_id,
            dispatch_started=dispatch_started,
            available_at=datetime.now(UTC) + _POLL_INTERVAL,
            cancellation_requested=cancellation_requested,
        )

    async def _finish_failure(
        self,
        lease: ImageBuildExecutionLease,
        failure_code: str,
        *,
        workflow_run_id: str | None = None,
        retryable: bool = False,
    ) -> bool:
        return await self._repository.finish(
            lease,
            outcome="failed",
            failure_code=failure_code,
            retryable=retryable,
            external_workflow_run_id=workflow_run_id,
        )

    async def cancel(self, *, build_id: UUID, generation: int) -> bool:
        if self._context_reader is None:
            return False
        context = await self._context_reader.load(
            ImageBuildExecutionContextRequest(build_id=build_id, generation=generation)
        )
        if context.execution_strategy != "customer_github_actions":
            return False
        lease = await self._repository.claim(
            build_id=build_id,
            generation=generation,
            attempt=None,
            execution_strategy="customer_github_actions",
        )
        if lease is None:
            return False
        provider_input = ImageBuildProviderInput.from_context(context).model_copy(
            update={
                "external_workflow_run_id": lease.workflow_run_id,
                "started_at": lease.started_at,
            }
        )
        try:
            cancelled = await self._provider.cancel(provider_input)
        except ExternalImageBuildProviderFailure as error:
            if not error.retryable:
                return await self._finish_failure(
                    lease, error.code, workflow_run_id=lease.workflow_run_id
                )
            return await self._defer(
                lease,
                lease.workflow_run_id,
                dispatch_started=True,
                cancellation_requested=True,
            )
        if cancelled:
            return await self._finish_failure(
                lease, "workflow_cancelled", workflow_run_id=lease.workflow_run_id
            )
        return await self._defer(
            lease,
            lease.workflow_run_id,
            dispatch_started=True,
            cancellation_requested=True,
        )
