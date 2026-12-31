"""Execute one Backend-approved deployment provider operation under a Worker lease."""

import asyncio
import re
from uuid import UUID

from ownlayer_contracts.delivery import DeploymentRuntimeContext
from worker.jobs.deployments.contracts import (
    ContainerDeploymentProvider,
    DeploymentProviderFailure,
    DeploymentRuntimeEnvironment,
    DeploymentRuntimeEnvironmentReader,
)
from worker.jobs.deployments.execution_contracts import (
    DeploymentExecutionLease,
    WorkerDeploymentExecutionRepository,
)

_MAX_LOG_BYTES = 65_536
_ANSI_ESCAPE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)(\b[A-Z0-9_-]*(?:password|passwd|token|secret|authorization|"
    r"api[_-]?key|cookie|credential|private[_-]?key)[A-Z0-9_-]*\b[\"']?\s*[:=]\s*[\"']?)"
    r"[^\s,;\"']+"
)
_URL_CREDENTIAL = re.compile(r"(?i)(://[^:/@\s]+:)[^/@\s]+(@)")


class ExecuteDeploymentOperationJob:
    def __init__(
        self,
        repository: WorkerDeploymentExecutionRepository,
        provider: ContainerDeploymentProvider | None,
        runtime_environment: DeploymentRuntimeEnvironmentReader,
    ) -> None:
        self._repository = repository
        self._provider = provider
        self._runtime_environment = runtime_environment

    async def execute(self, *, deployment_id: UUID, generation: int) -> bool:
        runtime = await self._runtime_environment.resolve(
            deployment_id=deployment_id,
            generation=generation,
        )
        context = runtime.execution_context
        if context is None:
            raise DeploymentProviderFailure("deployment_runtime_context_invalid", retryable=False)
        if (context.deployment_id, context.generation) != (deployment_id, generation):
            raise DeploymentProviderFailure("deployment_runtime_context_invalid", retryable=False)
        lease = await self._repository.claim(context)
        if lease is None:
            return False
        claim_lost = asyncio.Event()
        heartbeat = asyncio.create_task(self._heartbeat(lease, claim_lost))
        try:
            if self._provider is None:
                return await self._finish_failure(
                    lease, "deployment_provider_unavailable", retryable=False
                )
            if context.status == "deploying":
                endpoint = await self._provider.deploy(context, runtime)
                if claim_lost.is_set():
                    return False
                logs = await self._safe_logs(context, runtime)
                return await self._repository.finish(
                    lease,
                    outcome="succeeded",
                    endpoint=endpoint,
                    log_content=logs,
                )
            if context.status == "verifying":
                healthy = await self._provider.healthy(context)
                if claim_lost.is_set():
                    return False
                if not isinstance(healthy, bool):
                    raise DeploymentProviderFailure("health_observation_invalid", retryable=False)
                if healthy:
                    retired = await self._provider.retire_superseded(context)
                    if claim_lost.is_set():
                        return False
                    if not retired:
                        raise DeploymentProviderFailure(
                            "deployment_cleanup_unavailable", retryable=True
                        )
                logs = await self._safe_logs(context, runtime)
                return await self._repository.finish(
                    lease,
                    outcome="succeeded",
                    healthy=healthy,
                    log_content=logs,
                )

            absent = await self._provider.delete(context)
            if claim_lost.is_set():
                return False
            if not isinstance(absent, bool):
                raise DeploymentProviderFailure(
                    "deployment_cleanup_observation_invalid", retryable=True
                )
            return await self._repository.finish(
                lease,
                outcome="succeeded",
                provider_absent=absent,
            )
        except DeploymentProviderFailure as error:
            return await self._finish_failure(lease, error.code, retryable=error.retryable)
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)

    async def _heartbeat(self, lease: DeploymentExecutionLease, claim_lost: asyncio.Event) -> None:
        while True:
            await asyncio.sleep(20)
            if not await self._repository.heartbeat(lease):
                claim_lost.set()
                return

    async def _finish_failure(
        self, lease: DeploymentExecutionLease, failure_code: str, *, retryable: bool
    ) -> bool:
        return await self._repository.finish(
            lease,
            outcome="failed",
            failure_code=failure_code,
            retryable=retryable,
        )

    async def _safe_logs(
        self, context: DeploymentRuntimeContext, runtime: DeploymentRuntimeEnvironment
    ) -> str | None:
        if self._provider is None:
            return None
        try:
            content = await self._provider.logs(context)
        except Exception:
            return None
        if not isinstance(content, str):
            return None
        for _name, value in runtime.variables:
            if value:
                content = content.replace(value, "[REDACTED]")
        content = _URL_CREDENTIAL.sub(r"\1[REDACTED]\2", content)
        content = _SECRET_ASSIGNMENT.sub(r"\1[REDACTED]", content)
        content = _ANSI_ESCAPE.sub("", content)
        content = "".join(
            character
            for character in content
            if character in "\n\r\t" or ord(character) >= 32 and ord(character) != 127
        )
        return content.encode("utf-8", errors="replace")[-_MAX_LOG_BYTES:].decode(
            "utf-8", errors="ignore"
        )
