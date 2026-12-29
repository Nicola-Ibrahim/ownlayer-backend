"""Coordinate one durable deployment generation outside database transactions."""

import asyncio
import re
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from hub.domain.delivery.application_deployment import (
    ApplicationDeployment,
    ApplicationDeploymentRetryPolicy,
    ApplicationDeploymentStatus,
)
from hub.domain.environments.instance import EnvironmentInstance
from hub.domain.errors import TransitionViolation
from worker.jobs.deployments.contracts import (
    ApplicationDeploymentClaim,
    ApplicationDeploymentExecutionRepository,
    ApplicationDeploymentTransitionCandidate,
    ContainerDeploymentProvider,
    DeploymentEffectGuard,
    DeploymentProviderFailure,
    DeploymentRuntimeEnvironment,
    DeploymentRuntimeEnvironmentReader,
)

_CLAIM_DURATION = timedelta(seconds=60)
_HEALTH_RETRY_DELAY = timedelta(seconds=5)
_CLEANUP_RETRY_DELAY = timedelta(seconds=15)
_MAX_DEPLOYMENT_LOG_BYTES = 65_536
_ANSI_ESCAPE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)(\b[A-Z0-9_-]*(?:password|passwd|token|secret|authorization|"
    r"api[_-]?key|cookie|credential|private[_-]?key)[A-Z0-9_-]*\b[\"']?\s*[:=]\s*[\"']?)"
    r"[^\s,;\"']+"
)
_URL_CREDENTIAL = re.compile(r"(?i)(://[^:/@\s]+:)[^/@\s]+(@)")


class DeployApplicationJob:
    def __init__(
        self,
        repository: ApplicationDeploymentExecutionRepository,
        provider: ContainerDeploymentProvider | None,
        retry_policy: ApplicationDeploymentRetryPolicy,
        effect_guard: DeploymentEffectGuard,
        runtime_environment: DeploymentRuntimeEnvironmentReader,
    ) -> None:
        self._repository = repository
        self._provider = provider
        self._retry_policy = retry_policy
        self._effect_guard = effect_guard
        self._runtime_environment = runtime_environment

    async def execute(self, *, deployment_id: UUID, generation: int) -> bool:
        async with self._effect_guard(deployment_id) as acquired:
            if not acquired:
                return False
            claim = await self._claim(deployment_id=deployment_id, generation=generation)
            if claim is None:
                return False
            claim_lost = asyncio.Event()
            heartbeat = asyncio.create_task(self._heartbeat(claim, claim_lost))
            try:
                return await self._process_claim(claim, claim_lost)
            finally:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)

    async def _process_claim(
        self, claim: ApplicationDeploymentClaim, claim_lost: asyncio.Event
    ) -> bool:
        deployment = claim.deployment
        assert deployment.environment_id is not None
        runtime_environment: DeploymentRuntimeEnvironment | None = None
        if self._provider is None:
            if deployment.status is ApplicationDeploymentStatus.DELETING:
                await self._release_for_cleanup(claim)
            else:
                await self._fail(claim, "deployment_provider_unavailable", retryable=False)
            return True
        try:
            if deployment.status is ApplicationDeploymentStatus.DEPLOYING:
                candidate = await self._candidate(claim)
                if candidate is None:
                    return True
                deployment = candidate.deployment
                assert deployment.environment_id is not None
                if deployment.status is ApplicationDeploymentStatus.DEPLOYING:
                    runtime_environment = await self._runtime_environment.resolve(
                        deployment=deployment,
                        environment=candidate.environment,
                    )
                    endpoint = await self._provider.deploy(deployment, runtime_environment)
                    if claim_lost.is_set():
                        return True
                    log_content = await self._safe_logs(deployment, runtime_environment)
                    candidate = await self._candidate(claim)
                    if candidate is None:
                        return True
                    deployment = candidate.deployment.record_endpoint(
                        generation=claim.deployment.generation,
                        claim_token=claim.claim_token,
                        endpoint=endpoint,
                        now=candidate.observed_at,
                    )
                    if not await self._persist(
                        claim,
                        candidate,
                        deployment,
                        available_at=None,
                        log_content=log_content,
                    ):
                        return True

            candidate = await self._candidate(claim)
            if candidate is None:
                return True
            deployment = candidate.deployment
            assert deployment.environment_id is not None
            if deployment.status is ApplicationDeploymentStatus.VERIFYING:
                healthy = await self._provider.healthy(deployment)
                if claim_lost.is_set():
                    return True
                if not isinstance(healthy, bool):
                    raise DeploymentProviderFailure("health_observation_invalid", retryable=False)
                runtime_environment = await self._runtime_environment.resolve(
                    deployment=deployment,
                    environment=candidate.environment,
                )
                log_content = await self._safe_logs(deployment, runtime_environment)
                if healthy:
                    superseded_retired = await self._provider.retire_superseded(deployment)
                    if claim_lost.is_set():
                        return True
                    if not isinstance(superseded_retired, bool):
                        raise DeploymentProviderFailure(
                            "deployment_cleanup_observation_invalid", retryable=True
                        )
                    if not superseded_retired:
                        released = deployment.release_claim(
                            generation=claim.deployment.generation,
                            claim_token=claim.claim_token,
                            now=candidate.observed_at,
                        )
                        await self._persist(
                            claim,
                            candidate,
                            released,
                            available_at=candidate.observed_at + _HEALTH_RETRY_DELAY,
                            log_content=log_content,
                        )
                        return True
                    completed = deployment.verify_health(
                        generation=claim.deployment.generation,
                        claim_token=claim.claim_token,
                        healthy=True,
                        now=candidate.observed_at,
                    )
                    environment = candidate.environment
                    if environment is not None:
                        environment = environment.confirm_deployment_ready(
                            generation=environment.generation,
                            deployment_id=deployment.id,
                            project_id=deployment.project_id,
                            environment_id=deployment.environment_id,
                            now=candidate.observed_at,
                        )
                    await self._persist(
                        claim,
                        candidate,
                        completed,
                        available_at=None,
                        environment=environment,
                        log_content=log_content,
                    )
                    return True
                if self._health_timed_out(deployment, candidate.observed_at):
                    await self._fail_candidate(
                        claim,
                        candidate,
                        "health_check_failed",
                        retryable=True,
                        log_content=log_content,
                    )
                    return True
                released = deployment.release_claim(
                    generation=claim.deployment.generation,
                    claim_token=claim.claim_token,
                    now=candidate.observed_at,
                )
                await self._persist(
                    claim,
                    candidate,
                    released,
                    available_at=candidate.observed_at + _HEALTH_RETRY_DELAY,
                    log_content=log_content,
                )
                return True
            if deployment.status is ApplicationDeploymentStatus.DELETING:
                absent = await self._provider.delete(deployment)
                if claim_lost.is_set():
                    return True
                if not isinstance(absent, bool):
                    raise DeploymentProviderFailure("deletion_observation_invalid", retryable=True)
                environment = None
                if (
                    absent
                    and candidate.environment is not None
                    and deployment.id in candidate.environment.pending_deployment_cleanup_ids
                ):
                    environment = candidate.environment.confirm_deployment_cleanup(
                        generation=candidate.environment.generation,
                        deployment_id=deployment.id,
                        project_id=deployment.project_id,
                        environment_id=deployment.environment_id,
                        absent=True,
                        now=candidate.observed_at,
                    )
                if absent:
                    deleted = deployment.confirm_deleted(
                        generation=claim.deployment.generation,
                        claim_token=claim.claim_token,
                        provider_absent=True,
                        now=candidate.observed_at,
                    )
                    await self._persist(
                        claim,
                        candidate,
                        deleted,
                        available_at=None,
                        environment=environment,
                    )
                else:
                    released = deployment.release_claim(
                        generation=claim.deployment.generation,
                        claim_token=claim.claim_token,
                        now=candidate.observed_at,
                    )
                    await self._persist(
                        claim,
                        candidate,
                        released,
                        available_at=candidate.observed_at + _CLEANUP_RETRY_DELAY,
                    )
                return True
            return True
        except DeploymentProviderFailure as error:
            if deployment.status is ApplicationDeploymentStatus.DELETING:
                await self._release_for_cleanup(claim)
            else:
                log_content = await self._safe_logs(deployment, runtime_environment)
                await self._fail(
                    claim,
                    error.code,
                    retryable=error.retryable,
                    log_content=log_content,
                )
            return True
        except Exception:
            if deployment.status is ApplicationDeploymentStatus.DELETING:
                await self._release_for_cleanup(claim)
            else:
                log_content = await self._safe_logs(deployment, runtime_environment)
                await self._fail(
                    claim,
                    "deployment_provider_unavailable",
                    retryable=True,
                    log_content=log_content,
                )
            return True

    async def _heartbeat(
        self, claim: ApplicationDeploymentClaim, claim_lost: asyncio.Event
    ) -> None:
        while True:
            await asyncio.sleep(20)
            candidate = await self._candidate(claim)
            if candidate is None:
                claim_lost.set()
                return
            try:
                renewed = candidate.deployment.renew_claim(
                    generation=candidate.deployment.generation,
                    claim_token=claim.claim_token,
                    claim_expires_at=candidate.observed_at + _CLAIM_DURATION,
                    now=candidate.observed_at,
                )
            except TransitionViolation:
                claim_lost.set()
                return
            if not await self._persist(claim, candidate, renewed, available_at=None):
                claim_lost.set()
                return

    async def _claim(
        self, *, deployment_id: UUID, generation: int
    ) -> ApplicationDeploymentClaim | None:
        for _ in range(3):
            candidate = await self._repository.claim_candidate(
                deployment_id=deployment_id, generation=generation
            )
            if candidate is None:
                return None
            deployment = candidate.deployment
            token = uuid4()
            expires_at = candidate.observed_at + _CLAIM_DURATION
            try:
                if deployment.status is ApplicationDeploymentStatus.REQUESTED:
                    transitioned = deployment.start(
                        generation=generation,
                        provider_reference=f"devhub:{deployment.id}",
                        claim_token=token,
                        claim_expires_at=expires_at,
                        now=candidate.observed_at,
                    )
                elif deployment.status is ApplicationDeploymentStatus.DELETING:
                    transitioned = deployment.claim_cleanup(
                        generation=generation,
                        claim_token=token,
                        claim_expires_at=expires_at,
                        now=candidate.observed_at,
                    )
                else:
                    transitioned = deployment.reclaim(
                        generation=generation,
                        claim_token=token,
                        claim_expires_at=expires_at,
                        now=candidate.observed_at,
                    )
            except TransitionViolation:
                continue
            claim = await self._repository.persist_claim(
                expected=candidate, deployment=transitioned
            )
            if claim is not None:
                return claim
        return None

    async def _candidate(
        self, claim: ApplicationDeploymentClaim
    ) -> ApplicationDeploymentTransitionCandidate | None:
        return await self._repository.transition_candidate(claim)

    async def _persist(
        self,
        claim: ApplicationDeploymentClaim,
        candidate: ApplicationDeploymentTransitionCandidate,
        deployment: ApplicationDeployment,
        *,
        available_at: datetime | None,
        environment: EnvironmentInstance | None = None,
        log_content: str | None = None,
    ) -> bool:
        return await self._repository.persist_transition(
            claim=claim,
            expected=candidate,
            deployment=deployment,
            available_at=available_at,
            environment=environment,
            log_content=log_content,
        )

    async def _safe_logs(
        self,
        deployment: ApplicationDeployment,
        runtime_environment: DeploymentRuntimeEnvironment | None,
    ) -> str | None:
        if self._provider is None or runtime_environment is None:
            return None
        try:
            content = await self._provider.logs(deployment)
        except Exception:
            return None
        if not isinstance(content, str):
            return None
        if runtime_environment is not None:
            for _name, value in runtime_environment.variables:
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
        encoded = content.encode("utf-8", errors="replace")
        return encoded[-_MAX_DEPLOYMENT_LOG_BYTES:].decode("utf-8", errors="ignore")

    async def _fail(
        self,
        claim: ApplicationDeploymentClaim,
        failure_code: str,
        *,
        retryable: bool,
        log_content: str | None = None,
    ) -> bool:
        candidate = await self._candidate(claim)
        if candidate is None:
            return False
        return await self._fail_candidate(
            claim,
            candidate,
            failure_code,
            retryable=retryable,
            log_content=log_content,
        )

    async def _fail_candidate(
        self,
        claim: ApplicationDeploymentClaim,
        candidate: ApplicationDeploymentTransitionCandidate,
        failure_code: str,
        *,
        retryable: bool,
        log_content: str | None = None,
    ) -> bool:
        safe_code = (
            failure_code
            if re.fullmatch(r"[a-z][a-z0-9_]{0,79}", failure_code)
            else "deployment_provider_unavailable"
        )
        deployment = candidate.deployment
        try:
            failed = deployment.fail(
                generation=deployment.generation,
                claim_token=claim.claim_token,
                failure_code=safe_code,
                now=candidate.observed_at,
            )
            retry_at = None
            if self._retry_policy.permits(attempts=failed.attempts, retryable=retryable):
                retryable_deployment = failed.retry(
                    now=candidate.observed_at + timedelta(seconds=1),
                    max_attempts=self._retry_policy.max_attempts,
                )
                deployment = retryable_deployment
                retry_at = candidate.observed_at + self._retry_policy.delay_after(
                    attempts=failed.attempts
                )
            else:
                deployment = failed
        except TransitionViolation:
            return False
        environment = candidate.environment
        if retry_at is None and environment is not None:
            try:
                environment = environment.fail(
                    generation=environment.generation,
                    failure_code=safe_code,
                    now=candidate.observed_at,
                )
            except TransitionViolation:
                environment = None
        else:
            environment = None
        return await self._persist(
            claim,
            candidate,
            deployment,
            available_at=retry_at,
            environment=environment,
            log_content=log_content,
        )

    async def _release_for_cleanup(self, claim: ApplicationDeploymentClaim) -> bool:
        candidate = await self._candidate(claim)
        if candidate is None:
            return False
        try:
            released = candidate.deployment.release_claim(
                generation=candidate.deployment.generation,
                claim_token=claim.claim_token,
                now=candidate.observed_at,
            )
        except TransitionViolation:
            return False
        return await self._persist(
            claim,
            candidate,
            released,
            available_at=candidate.observed_at + _CLEANUP_RETRY_DELAY,
        )

    @staticmethod
    def _health_timed_out(deployment: ApplicationDeployment, now: datetime) -> bool:
        return deployment.started_at is not None and now >= deployment.started_at + timedelta(
            seconds=deployment.specification.health_check.timeout_seconds
        )
