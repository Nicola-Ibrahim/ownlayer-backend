"""Execute one durable, immutable source build outside database transactions."""

import asyncio
import re
from datetime import timedelta
from uuid import UUID, uuid4

from hub.domain.delivery.artifact import OciImageArtifact
from hub.domain.delivery.image_build import ImageBuildRetryPolicy, ImageBuildStatus
from hub.domain.errors import TransitionViolation
from worker.jobs.builds.contracts import (
    ImageBuildCancellation,
    ImageBuildClaim,
    ImageBuilder,
    ImageBuildExecutionCancelled,
    ImageBuildExecutionOutput,
    ImageBuildExecutionRepository,
    ImageBuildFailure,
    ImageBuildSourceFailure,
    ImageBuildSourceProvider,
)

_CLAIM_DURATION = timedelta(seconds=45)


class BuildImageJob:
    def __init__(
        self,
        repository: ImageBuildExecutionRepository,
        source: ImageBuildSourceProvider,
        builder: ImageBuilder | None,
        retry_policy: ImageBuildRetryPolicy,
        *,
        execution_timeout_seconds: int = 1800,
    ) -> None:
        if (
            isinstance(execution_timeout_seconds, bool)
            or not isinstance(execution_timeout_seconds, int)
            or execution_timeout_seconds < 1
        ):
            raise ValueError("Build execution timeout must be a positive number of seconds.")
        self.repository = repository
        self.source = source
        self.builder = builder
        self.retry_policy = retry_policy
        self.execution_timeout_seconds = execution_timeout_seconds

    async def execute(self, *, build_id: UUID, generation: int) -> bool:
        claim = await self._claim(build_id=build_id, generation=generation)
        if claim is None:
            return False
        if self.builder is None:
            await self._record_failure(claim, "builder_unavailable")
            return True

        claim_lost = asyncio.Event()
        cancellation = ImageBuildCancellation()
        heartbeat = asyncio.create_task(self._heartbeat(claim, claim_lost, cancellation))
        try:
            async with asyncio.timeout(self.execution_timeout_seconds):
                archive = await self.source.source_archive(claim.build)
                if cancellation.cancelled:
                    return True
                if archive.source_revision != claim.build.source_revision:
                    await self._record_failure(claim, "source_revision_mismatch")
                    return True
                output = await self.builder.build_and_publish(
                    claim.build, archive.content, cancellation
                )
                if claim_lost.is_set():
                    return True
                await self._record_success(claim, output)
            return True
        except TimeoutError:
            cancellation.cancel()
            if not claim_lost.is_set():
                await self._record_failure(
                    claim,
                    "build_execution_timeout",
                    retryable=True,
                )
            return True
        except ImageBuildExecutionCancelled:
            return True
        except ImageBuildFailure as error:
            if cancellation.cancelled:
                return True
            await self._record_failure(
                claim,
                error.code,
                retryable=error.retryable,
                build_log=error.log_content,
            )
            return True
        except ImageBuildSourceFailure as error:
            if cancellation.cancelled:
                return True
            await self._record_failure(claim, error.code, retryable=error.retryable)
            return True
        except Exception:
            if cancellation.cancelled:
                return True
            # Provider errors and response bodies may contain source or credential data.
            await self._record_failure(claim, "build_provider_unavailable", retryable=True)
            return True
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)

    async def _claim(self, *, build_id: UUID, generation: int) -> ImageBuildClaim | None:
        provider_reference = f"docker-build:{build_id}:{generation}"
        for _ in range(3):
            candidate = await self.repository.claim_candidate(
                build_id=build_id,
                generation=generation,
            )
            if candidate is None:
                return None
            claim_token = uuid4()
            claim_expires_at = candidate.observed_at + _CLAIM_DURATION
            try:
                if candidate.build.status is ImageBuildStatus.QUEUED:
                    build = candidate.build.start(
                        generation=generation,
                        provider_reference=provider_reference,
                        claim_token=claim_token,
                        claim_expires_at=claim_expires_at,
                        now=candidate.observed_at,
                    )
                else:
                    build = candidate.build.reclaim(
                        generation=generation,
                        claim_token=claim_token,
                        claim_expires_at=claim_expires_at,
                        now=candidate.observed_at,
                    )
            except TransitionViolation:
                continue
            environment = candidate.environment
            if environment is not None:
                try:
                    updated_environment = environment.start_build(
                        generation=environment.generation,
                        now=candidate.observed_at,
                    )
                except TransitionViolation:
                    return None
                environment = (
                    updated_environment if updated_environment != candidate.environment else None
                )
            claim = await self.repository.persist_claim(
                expected=candidate,
                build=build,
                environment=environment,
            )
            if claim is not None:
                return claim
        return None

    async def _heartbeat(
        self,
        claim: ImageBuildClaim,
        claim_lost: asyncio.Event,
        cancellation: ImageBuildCancellation,
    ) -> None:
        while True:
            await asyncio.sleep(10)
            if not await self._renew_claim(claim):
                claim_lost.set()
                cancellation.cancel()
                return

    async def _renew_claim(self, claim: ImageBuildClaim) -> bool:
        candidate = await self.repository.transition_candidate(claim)
        if candidate is None:
            return False
        try:
            build = candidate.build.renew_claim(
                generation=claim.build.generation,
                claim_token=claim.claim_token,
                claim_expires_at=candidate.observed_at + _CLAIM_DURATION,
                now=candidate.observed_at,
            )
        except TransitionViolation:
            return False
        return await self.repository.persist_transition(
            claim=claim,
            expected=candidate,
            build=build,
            retry_at=None,
        )

    async def _record_success(
        self, claim: ImageBuildClaim, output: ImageBuildExecutionOutput
    ) -> bool:
        candidate = await self.repository.transition_candidate(claim)
        if candidate is None:
            return False
        build = candidate.build
        image = output.image
        artifact = OciImageArtifact(
            id=uuid4(),
            build_id=build.id,
            project_id=build.project_id,
            repository_id=build.repository_id,
            source_revision=build.source_revision,
            configuration_digest=build.configuration_digest,
            architecture=build.architecture,
            registry=image.registry,
            image_repository=image.image_repository,
            digest=image.digest,
            created_at=candidate.observed_at,
        )
        try:
            completed = build.succeed(
                generation=build.generation,
                claim_token=claim.claim_token,
                artifact=artifact,
                now=candidate.observed_at,
            )
        except TransitionViolation:
            return False
        environment = candidate.environment
        if environment is not None:
            try:
                if candidate.observed_at >= environment.expires_at:
                    environment = environment.expire(now=candidate.observed_at)
                else:
                    environment = environment.confirm_build_ready(
                        build_id=build.id,
                        now=candidate.observed_at,
                    )
            except TransitionViolation:
                return False
        preview_deployment_handoff = (
            completed.status is ImageBuildStatus.SUCCEEDED
            and environment is not None
            and environment.preview_deployment_is_ready
        )
        return await self.repository.persist_transition(
            claim=claim,
            expected=candidate,
            build=completed,
            retry_at=None,
            environment=environment,
            build_log=output.log_content,
            preview_deployment_handoff=preview_deployment_handoff,
        )

    async def _record_failure(
        self,
        claim: ImageBuildClaim,
        failure_code: str,
        *,
        retryable: bool = False,
        build_log: str | None = None,
    ) -> bool:
        candidate = await self.repository.transition_candidate(claim)
        if candidate is None:
            return False
        safe_code = (
            failure_code
            if re.fullmatch(r"[a-z][a-z0-9_]{0,79}", failure_code)
            else "build_provider_unavailable"
        )
        build = candidate.build
        try:
            failed = build.fail(
                generation=build.generation,
                claim_token=claim.claim_token,
                failure_code=safe_code,
                now=candidate.observed_at,
            )
            retry_at = None
            environment_expired = (
                candidate.environment is not None
                and candidate.observed_at >= candidate.environment.expires_at
            )
            if not environment_expired and self.retry_policy.permits(
                attempts=failed.attempts, retryable=retryable
            ):
                build = failed.retry(
                    now=candidate.observed_at,
                    max_attempts=self.retry_policy.max_attempts,
                )
                retry_at = candidate.observed_at + self.retry_policy.delay_after(
                    attempts=failed.attempts
                )
            else:
                build = failed
        except TransitionViolation:
            return False
        environment = candidate.environment
        if environment_expired and environment is not None:
            try:
                environment = environment.expire(now=candidate.observed_at)
            except TransitionViolation:
                environment = None
        elif retry_at is None and environment is not None:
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
        return await self.repository.persist_transition(
            claim=claim,
            expected=candidate,
            build=build,
            retry_at=retry_at,
            environment=environment,
            build_log=build_log,
        )
