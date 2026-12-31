"""Execute one customer-owned deployment workflow observation under a Worker lease."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from ownlayer_contracts.delivery import (
    CustomerWorkflowDeploymentContext,
    CustomerWorkflowDeploymentContextRequest,
    CustomerWorkflowDeploymentResultMessage,
    DeploymentEndpointContext,
)
from worker.jobs.deployments.contracts import (
    CustomerWorkflowDeploymentContextReader,
    CustomerWorkflowDeploymentProvider,
    ExternalDeploymentProviderFailure,
)
from worker.jobs.deployments.execution_contracts import (
    DeploymentExecutionLease,
    WorkerDeploymentExecutionRepository,
)

_RUN_VISIBILITY_TIMEOUT = timedelta(minutes=10)


class ExecuteCustomerDeploymentWorkflowJob:
    def __init__(
        self,
        repository: WorkerDeploymentExecutionRepository,
        provider: CustomerWorkflowDeploymentProvider,
        context_reader: CustomerWorkflowDeploymentContextReader | None,
    ) -> None:
        self._repository = repository
        self._provider = provider
        self._context_reader = context_reader

    async def execute(
        self, *, deployment_id: UUID, generation: int, version: int | None = None
    ) -> bool:
        if self._context_reader is None:
            raise ExternalDeploymentProviderFailure(
                "customer_deployment_context_unavailable", retryable=True
            )
        context = await self._context_reader.get(
            CustomerWorkflowDeploymentContextRequest(
                deployment_id=deployment_id, generation=generation
            )
        )
        if (context.deployment_id, context.generation) != (deployment_id, generation) or (
            version is not None and context.version != version
        ):
            return False
        lease = await self._repository.claim(context)
        if lease is None:
            return False
        context = context.model_copy(
            update={"external_workflow_run_id": lease.provider_workflow_run_id}
        )
        lost = asyncio.Event()
        heartbeat = asyncio.create_task(self._heartbeat(lease, lost))
        try:
            now = datetime.now(UTC)
            if context.status == "requested":
                run_id = await self._provider.dispatch(context)
                if lost.is_set():
                    return False
                status: Literal[
                    "not_found", "queued", "in_progress", "awaiting_result", "succeeded", "failed"
                ]
                if run_id is None:
                    status = "not_found"
                else:
                    status = "queued"
                return await self._finish(
                    lease,
                    context,
                    status=status,
                    run_id=run_id,
                    observed_at=now,
                )
            observation = await self._provider.observe(context)
            if lost.is_set():
                return False
            status = observation.status
            failure_code = None
            if (
                status == "not_found"
                and observation.run_id is None
                and datetime.now(UTC) - lease.started_at >= _RUN_VISIBILITY_TIMEOUT
            ):
                status = "failed"
                failure_code = "workflow_run_not_observed"
            return await self._finish(
                lease,
                context,
                status=status,
                run_id=observation.run_id,
                endpoint=observation.endpoint,
                observed_at=observation.observed_at,
                failure_code=failure_code
                or ("customer_workflow_failed" if status == "failed" else None),
            )
        except ExternalDeploymentProviderFailure as error:
            if error.retryable and not error.side_effect_may_have_started:
                failure = CustomerWorkflowDeploymentResultMessage(
                    deployment_id=context.deployment_id,
                    project_id=context.project_id,
                    project_environment_id=context.project_environment_id,
                    generation=context.generation,
                    expected_version=context.version,
                    attempt=lease.attempt,
                    status="failed",
                    observed_at=datetime.now(UTC),
                    failure_code=error.code,
                )
                return await self._repository.finish_customer_workflow(
                    lease, failure, retryable=True
                )
            if error.side_effect_may_have_started:
                return await self._finish(
                    lease,
                    context,
                    status=(
                        "awaiting_result"
                        if context.external_workflow_run_id is not None
                        else "not_found"
                    ),
                    run_id=context.external_workflow_run_id,
                    observed_at=datetime.now(UTC),
                )
            result = CustomerWorkflowDeploymentResultMessage(
                deployment_id=context.deployment_id,
                project_id=context.project_id,
                project_environment_id=context.project_environment_id,
                generation=context.generation,
                expected_version=context.version,
                attempt=lease.attempt,
                status="failed",
                observed_at=datetime.now(UTC),
                failure_code=error.code,
            )
            return await self._repository.finish_customer_workflow(lease, result)
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)

    async def _heartbeat(self, lease: DeploymentExecutionLease, lost: asyncio.Event) -> None:
        while True:
            await asyncio.sleep(20)
            if not await self._repository.heartbeat(lease):
                lost.set()
                return

    async def _finish(
        self,
        lease: DeploymentExecutionLease,
        context: CustomerWorkflowDeploymentContext,
        *,
        status: Literal[
            "not_found", "queued", "in_progress", "awaiting_result", "succeeded", "failed"
        ],
        run_id: str | None,
        observed_at: datetime,
        endpoint: DeploymentEndpointContext | None = None,
        failure_code: str | None = None,
    ) -> bool:
        result = CustomerWorkflowDeploymentResultMessage(
            deployment_id=context.deployment_id,
            project_id=context.project_id,
            project_environment_id=context.project_environment_id,
            generation=context.generation,
            expected_version=context.version,
            attempt=lease.attempt,
            status=status,
            observed_at=observed_at,
            run_id=run_id,
            endpoint=endpoint,
            failure_code=failure_code,
        )
        return await self._repository.finish_customer_workflow(lease, result)
