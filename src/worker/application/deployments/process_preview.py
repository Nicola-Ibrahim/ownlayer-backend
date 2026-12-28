"""Create a deployment from a durable preview plan after its prerequisites are ready."""

from datetime import datetime, timedelta
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, ConfigDict

from hub.application.interfaces.delivery import (
    BuildRepository,
    DeploymentRepository,
)
from hub.application.interfaces.environments import EnvironmentInstanceRepository
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.messages.delivery import DeploymentExecutionRequested
from hub.application.messages.environments import PreviewDeploymentRequested
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.build import BuildStatus
from hub.domain.delivery.deployment import Deployment, DeploymentStatus
from hub.domain.environments.instance import EnvironmentDependency
from hub.domain.errors import TransitionViolation
from hub.domain.resources.target import InfrastructureTarget, TargetCapability
from worker.application.interfaces.outbox import OutboxRecovery


class PreviewDeploymentScheduled(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    deployment_id: UUID
    environment_id: UUID
    status: DeploymentStatus
    generation: int


class ProcessPreviewDeploymentHandler:
    def __init__(
        self,
        builds: BuildRepository,
        deployments: DeploymentRepository,
        environments: EnvironmentInstanceRepository,
        outbox: TransactionalOutbox,
        target: InfrastructureTarget,
    ) -> None:
        self._builds = builds
        self._deployments = deployments
        self._environments = environments
        self._outbox = outbox
        self._target = target

    async def process(
        self, *, project_id: UUID, environment_id: UUID, build_id: UUID
    ) -> PreviewDeploymentScheduled | None:
        environment = await self._environments.get(
            project_id=project_id,
            instance_id=environment_id,
        )
        if (
            environment is None
            or environment.build_id != build_id
            or environment.source_repository_id is None
            or environment.deployment_specification is None
        ):
            return None

        build = await self._builds.get(
            project_id=project_id,
            repository_id=environment.source_repository_id,
            build_id=build_id,
        )
        if build is None:
            return None
        if (
            build.project_id != environment.project_id
            or build.repository_id != environment.source_repository_id
            or build.source_revision != environment.source_revision
        ):
            now = await self._environments.current_time()
            try:
                failed_environment = environment.fail(
                    generation=environment.generation,
                    failure_code="preview_build_mismatch",
                    now=now,
                )
            except TransitionViolation:
                return None
            if not await self._environments.save(failed_environment):
                raise HubApplicationError(
                    "environment_changed",
                    "Environment state changed while validating its source build",
                    kind="conflict",
                )
            return None
        if build.status is not BuildStatus.SUCCEEDED:
            return None

        deployment_id = uuid5(
            NAMESPACE_URL,
            f"developers-hub:preview-deployment:{environment.id}:{build.id}",
        )
        existing = await self._deployments.get(
            project_id=project_id,
            deployment_id=deployment_id,
        )
        if existing is not None:
            if (
                existing.environment_id != environment.id
                or existing.build_id != build.id
                or existing.specification != environment.deployment_specification
            ):
                return None
            return PreviewDeploymentScheduled(
                deployment_id=existing.id,
                environment_id=environment.id,
                status=existing.status,
                generation=existing.generation,
            )
        if not environment.preview_deployment_is_ready:
            return None
        if environment.deployment_specification.target_id != self._target.id:
            raise HubApplicationError(
                "deployment_target_unavailable",
                "The accepted preview deployment target is not configured",
                kind="unavailable",
            )
        self._target.require(TargetCapability.CONTAINER_DEPLOYMENT)
        capacity = await self._deployments.lock_capacity(
            target_id=self._target.id,
            capacity=self._target.capacity,
        )
        capacity.require_available(environment.deployment_specification.resources)
        now = await self._deployments.current_time()
        if now >= environment.expires_at:
            return None

        deployment = Deployment.request(
            deployment_id=deployment_id,
            environment_id=environment.id,
            environment_project_id=environment.project_id,
            build=build,
            target=self._target,
            specification=environment.deployment_specification,
            now=now,
        )
        updated_environment = environment.include_deployment(
            EnvironmentDependency(deployment.id, environment.project_id, environment.id),
            now=now,
        )
        await self._deployments.add(deployment)
        if not await self._environments.save(updated_environment):
            raise HubApplicationError(
                "environment_changed",
                "Environment changed while scheduling its preview deployment",
                kind="conflict",
            )
        await self._outbox.schedule(
            DeploymentExecutionRequested(
                deployment.id, deployment.generation, deployment.execution_strategy
            ),
            available_at=now,
        )
        return PreviewDeploymentScheduled(
            deployment_id=deployment.id,
            environment_id=environment.id,
            status=deployment.status,
            generation=deployment.generation,
        )


class RecoverPreviewDeploymentsHandler:
    def __init__(
        self, environments: EnvironmentInstanceRepository, recovery: OutboxRecovery
    ) -> None:
        self._environments = environments
        self._recovery = recovery

    async def execute(self, *, now: datetime, cooldown: timedelta, limit: int = 100) -> int:
        after: UUID | None = None
        messages: list[PreviewDeploymentRequested] = []
        while True:
            previews = await self._environments.preview_instances(after=after, limit=limit)
            if not previews:
                break
            after = previews[-1].id
            messages.extend(
                PreviewDeploymentRequested(
                    environment.project_id, environment.id, environment.build_id
                )
                for environment in previews
                if environment.preview_deployment_is_ready
                and environment.build_id is not None
                and environment.expires_at > now
            )
        return await self._recovery.rearm(messages, now=now, cooldown=cooldown)
