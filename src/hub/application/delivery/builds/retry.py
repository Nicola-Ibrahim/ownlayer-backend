"""Retry a terminal build and enqueue its new generation atomically."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.delivery import BuildRepository
from hub.application.interfaces.environments import EnvironmentInstanceRepository
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.messages.delivery import BuildExecutionRequested
from hub.application.resources.catalog import ApprovedResourceCatalog
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.build import BuildExecutionStrategy, BuildRetryPolicy, BuildStatus
from hub.domain.errors import TransitionViolation
from identity.contracts import AuthenticatedPrincipal
from shared.mediator import AuthorizationMetadata, Command, command_handler


class BuildRetried(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    build_id: UUID
    status: BuildStatus
    generation: int
    replayed: bool = False


class RetryBuildCommand(BaseModel, Command[BuildRetried]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.builds.retry", resource="repository"
    )

    project_id: UUID
    build_id: UUID
    idempotency_key: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")


@command_handler(RetryBuildCommand)
class RetryBuildHandler:
    def __init__(
        self,
        repository: BuildRepository,
        environments: EnvironmentInstanceRepository,
        outbox: TransactionalOutbox,
        catalog: ApprovedResourceCatalog,
        retry_policy: BuildRetryPolicy,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self._repository = repository
        self._environments = environments
        self._outbox = outbox
        self._catalog = catalog
        self._retry_policy = retry_policy
        self._principal = principal

    async def execute(self, command: RetryBuildCommand) -> BuildRetried:
        existing = await self._repository.find_retry_request(
            project_id=command.project_id,
            build_id=command.build_id,
            requester_id=self._principal.user_id,
            key=command.idempotency_key,
        )
        if existing is not None:
            return BuildRetried(
                build_id=command.build_id,
                status=BuildStatus.QUEUED,
                generation=existing.generation,
                replayed=True,
            )
        build = await self._repository.get_in_project_for_update(
            project_id=command.project_id, build_id=command.build_id
        )
        if build is None:
            raise HubApplicationError("build_not_found", "Build was not found", kind="not_found")
        existing = await self._repository.find_retry_request(
            project_id=command.project_id,
            build_id=command.build_id,
            requester_id=self._principal.user_id,
            key=command.idempotency_key,
        )
        if existing is not None:
            return BuildRetried(
                build_id=command.build_id,
                status=BuildStatus.QUEUED,
                generation=existing.generation,
                replayed=True,
            )
        if build.execution_strategy is BuildExecutionStrategy.HUB_MANAGED:
            target = self._catalog.require_target(build.target_id)
            capacity = await self._repository.lock_build_capacity(
                target_id=target.id,
                capacity=target.capacity,
            )
            capacity.require_available()
        now = await self._repository.current_time()
        try:
            retried = build.retry(now=now, max_attempts=self._retry_policy.max_attempts)
        except TransitionViolation as error:
            raise HubApplicationError(
                "build_not_retryable", "Build is not eligible for retry", kind="conflict"
            ) from error
        environment = await self._environments.get_for_build(
            project_id=build.project_id,
            build_id=build.id,
        )
        retry_environment = None
        if environment is not None:
            failure_code = build.failure_code or "build_cancelled"
            try:
                retry_environment = environment.retry_build(
                    build_id=build.id,
                    failure_code=failure_code,
                    now=now,
                )
            except TransitionViolation as error:
                raise HubApplicationError(
                    "build_not_retryable",
                    "The preview environment is not eligible for this build retry",
                    kind="conflict",
                ) from error
        retry_attempt = await self._repository.save_retry_request(
            build=retried,
            requester_id=self._principal.user_id,
            key=command.idempotency_key,
        )
        if retry_attempt is None:
            raise HubApplicationError(
                "build_changed", "Build state changed; retry the operation", kind="conflict"
            )
        if retry_attempt.replayed:
            return BuildRetried(
                build_id=command.build_id,
                status=BuildStatus.QUEUED,
                generation=retry_attempt.generation,
                replayed=True,
            )
        if retry_environment is not None and not await self._environments.save(retry_environment):
            raise HubApplicationError(
                "environment_changed",
                "Environment state changed; retry the operation",
                kind="conflict",
            )
        await self._outbox.schedule(
            BuildExecutionRequested(retried.id, retried.generation, retried.execution_strategy),
            available_at=now,
        )
        return BuildRetried(
            build_id=retried.id,
            status=retried.status,
            generation=retried.generation,
            replayed=False,
        )
