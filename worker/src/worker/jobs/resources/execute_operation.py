"""Execute provider effects from a Backend-authorized context."""

import asyncio
from collections.abc import Mapping
from typing import Literal
from uuid import UUID

from ownlayer_contracts.resources import (
    DatabaseExecutionSpecification,
    ResourceExecutionContextRequest,
    ResourceProviderEndpointMessage,
    VirtualMachineExecutionSpecification,
)
from worker.jobs.resources.contracts import (
    ComputeExecutionClaim,
    ComputeProvider,
    DatabaseExecutionClaim,
    DatabaseProvider,
    DeletionObservation,
    ProviderFailure,
    ResourceExecutionClaim,
    ResourceExecutionContextReader,
    ResourceExecutionLease,
    ResourceExecutionRepository,
    ResourceProviderEndpoint,
)


class ExecuteResourceOperationJob:
    def __init__(
        self,
        repository: ResourceExecutionRepository,
        context_reader: ResourceExecutionContextReader,
        providers: Mapping[str, DatabaseProvider | ComputeProvider],
    ) -> None:
        self._repository = repository
        self._context_reader = context_reader
        self._providers = providers

    async def _heartbeat(self, execution: ResourceExecutionLease) -> None:
        while True:
            await asyncio.sleep(20)
            if not await self._repository.heartbeat(execution):
                return

    async def execute(self, operation_id: UUID) -> bool:
        context = await self._context_reader.get(
            ResourceExecutionContextRequest(operation_id=operation_id)
        )
        if await self._repository.accept(context) is None:
            return False
        execution = await self._repository.claim(operation_id)
        if execution is None:
            return False

        provider = self._providers.get(execution.target_id)
        pulse = asyncio.create_task(self._heartbeat(execution))
        try:
            if provider is None:
                return await self._finish_failure(
                    execution, ProviderFailure("target_unavailable", False)
                )

            claim = ResourceExecutionClaim.from_context(context, claim_token=execution.claim_token)
            if isinstance(claim.specification, DatabaseExecutionSpecification):
                if not isinstance(provider, DatabaseProvider):
                    raise ProviderFailure("resource_provider_capability_mismatch", False)
                database_claim = DatabaseExecutionClaim(
                    operation_id=claim.operation_id,
                    resource_id=claim.resource_id,
                    installation_id=claim.installation_id,
                    generation=claim.generation,
                    claim_token=claim.claim_token,
                    action=claim.action,
                    target_id=claim.target_id,
                    specification=claim.specification,
                    credentials=claim.credentials,
                    provider_id=claim.provider_id,
                )
                if claim.action == "delete":
                    observation = await provider.delete(database_claim)
                    return await self._finish_deletion(execution, observation)
                elif claim.action == "reconcile":
                    observed_endpoint = await provider.inspect(database_claim)
                    if observed_endpoint is None:
                        raise ProviderFailure("resource_missing", False)
                    return await self._finish_success(execution, observed_endpoint)
                else:
                    endpoint = await provider.provision(database_claim)
                    return await self._finish_success(execution, endpoint)
            elif isinstance(claim.specification, VirtualMachineExecutionSpecification):
                if not isinstance(provider, ComputeProvider):
                    raise ProviderFailure("resource_provider_capability_mismatch", False)
                compute_claim = ComputeExecutionClaim(
                    operation_id=claim.operation_id,
                    resource_id=claim.resource_id,
                    installation_id=claim.installation_id,
                    generation=claim.generation,
                    claim_token=claim.claim_token,
                    action=claim.action,
                    target_id=claim.target_id,
                    specification=claim.specification,
                    credentials=claim.credentials,
                    provider_id=claim.provider_id,
                )
                if claim.action == "delete":
                    observation = await provider.delete(compute_claim)
                    return await self._finish_deletion(execution, observation)
                elif claim.action == "reconcile":
                    observed_endpoint = await provider.inspect(compute_claim)
                    if observed_endpoint is None:
                        raise ProviderFailure("resource_missing", False)
                    return await self._finish_success(execution, observed_endpoint)
                else:
                    endpoint = await provider.provision(compute_claim)
                    return await self._finish_success(execution, endpoint)
            else:
                raise ProviderFailure("resource_specification_unsupported", False)
        except ProviderFailure as error:
            return await self._finish_failure(execution, error)
        except Exception:
            return await self._finish_failure(
                execution, ProviderFailure("provider_unavailable", True)
            )
        finally:
            pulse.cancel()
            await asyncio.gather(pulse, return_exceptions=True)

    async def _finish_success(
        self, execution: ResourceExecutionLease, endpoint: ResourceProviderEndpoint
    ) -> bool:
        return await self._repository.finish(
            execution,
            outcome="succeeded",
            endpoint=ResourceProviderEndpointMessage(
                host=endpoint.host,
                port=endpoint.port,
                provider_id=endpoint.provider_id,
            ),
        )

    async def _finish_deletion(
        self, execution: ResourceExecutionLease, observation: DeletionObservation
    ) -> bool:
        if observation.absent and not observation.outstanding_provider_operations:
            outcome: Literal["succeeded", "failed", "uncertain"] = "succeeded"
            error_code = None
        elif observation.outstanding_provider_operations:
            outcome = "uncertain"
            error_code = "provider_operation_pending"
        else:
            outcome = "failed"
            error_code = "resource_not_absent"
        return await self._repository.finish(
            execution,
            outcome=outcome,
            error_code=error_code,
            provider_absent=observation.absent,
            outstanding_provider_operations=observation.outstanding_provider_operations,
        )

    async def _finish_failure(
        self, execution: ResourceExecutionLease, failure: ProviderFailure
    ) -> bool:
        return await self._repository.finish(
            execution,
            outcome="uncertain" if failure.uncertain else "failed",
            error_code=failure.code,
            provider_absent=False if execution.action == "delete" else None,
        )
