"""Create an accepted deployment for a ready preview environment."""

from typing import ClassVar
from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.delivery import (
    ApplicationDeploymentRepository,
    ImageBuildRepository,
)
from hub.application.interfaces.environments import EnvironmentInstanceRepository
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.resources.catalog import ApprovedResourceCatalog
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.application_deployment import (
    ApplicationDeployment,
)
from hub.domain.delivery.image_build import ImageBuildStatus
from hub.domain.delivery.target import ApplicationDeploymentTarget
from hub.domain.environments.instance import (
    EnvironmentDependency,
)
from hub.domain.errors import DomainError, TransitionViolation
from hub.domain.resources.target import TargetCapability
from ownlayer_contracts.delivery import (
    PreviewDeploymentScheduleRequest,
    PreviewDeploymentScheduleResult,
    application_deploy,
)


class ScheduleReadyPreviewCommand(BaseModel, Command[PreviewDeploymentScheduleResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.previews.schedule", mode="internal"
    )

    request: PreviewDeploymentScheduleRequest


@command_handler(ScheduleReadyPreviewCommand)
class ScheduleReadyPreviewHandler:
    def __init__(
        self,
        builds: ImageBuildRepository,
        deployments: ApplicationDeploymentRepository,
        environments: EnvironmentInstanceRepository,
        catalog: ApprovedResourceCatalog,
        outbox: TransactionalOutbox,
    ) -> None:
        self._builds = builds
        self._deployments = deployments
        self._environments = environments
        self._catalog = catalog
        self._outbox = outbox

    async def execute(
        self, command: ScheduleReadyPreviewCommand
    ) -> PreviewDeploymentScheduleResult:
        request = command.request
        environment = await self._environments.get(
            project_id=request.project_id,
            instance_id=request.environment_id,
        )
        build = await self._builds.get_in_project(
            project_id=request.project_id,
            build_id=request.build_id,
        )
        if environment is None or build is None:
            raise self._unavailable()

        deployment_id = uuid5(
            NAMESPACE_URL,
            f"developers-hub:preview-deployment:{environment.id}:{build.id}",
        )
        existing = await self._deployments.get(
            project_id=environment.project_id,
            deployment_id=deployment_id,
        )
        if existing is not None:
            if (
                existing.environment_id != environment.id
                or existing.build_id != build.id
                or existing.specification != environment.deployment_specification
            ):
                raise self._unavailable()
            return PreviewDeploymentScheduleResult(
                deployment_id=existing.id,
                environment_id=environment.id,
                build_id=build.id,
                generation=existing.generation,
            )

        specification = environment.deployment_specification
        if (
            build.status is not ImageBuildStatus.SUCCEEDED
            or build.deployable_artifact is None
            or build.project_id != environment.project_id
            or build.repository_id != environment.source_repository_id
            or build.source_revision != environment.source_revision
            or environment.build_id != build.id
            or not environment.preview_deployment_is_ready
            or specification is None
            or specification.target_id is None
        ):
            raise self._unavailable()

        target = self._catalog.require_target(specification.target_id)
        target.require(TargetCapability.CONTAINER_DEPLOYMENT)
        if (
            specification.resources.cpu_millis > target.capacity.cpu_millis
            or specification.resources.memory_bytes > target.capacity.memory_bytes
        ):
            raise HubApplicationError(
                "deployment_capacity_exceeded",
                "Requested workload exceeds the approved target capacity",
                kind="invalid",
            )

        now = await self._deployments.current_time()
        if now >= environment.expires_at:
            raise self._unavailable()
        capacity = await self._deployments.lock_capacity(
            target_id=target.id,
            capacity=target.capacity,
        )
        existing = await self._deployments.get(
            project_id=environment.project_id,
            deployment_id=deployment_id,
        )
        if existing is not None:
            if (
                existing.environment_id != environment.id
                or existing.build_id != build.id
                or existing.specification != specification
            ):
                raise self._unavailable()
            return PreviewDeploymentScheduleResult(
                deployment_id=existing.id,
                environment_id=environment.id,
                build_id=build.id,
                generation=existing.generation,
            )
        environment = await self._environments.get(
            project_id=request.project_id,
            instance_id=request.environment_id,
        )
        if environment is None or not environment.preview_deployment_is_ready:
            raise self._unavailable()
        capacity.require_available(specification.resources)
        deployment = ApplicationDeployment.request(
            deployment_id=deployment_id,
            environment_id=environment.id,
            environment_project_id=environment.project_id,
            build=build,
            target=ApplicationDeploymentTarget(
                id=target.id,
                name=target.name,
                maximum_resources=target.capacity.resources,
                maximum_cpu_millis=target.capacity.cpu_millis,
                maximum_memory_bytes=target.capacity.memory_bytes,
                maximum_storage_bytes=target.capacity.storage_bytes,
                available=target.available,
            ),
            specification=specification,
            now=now,
        )
        try:
            updated_environment = environment.include_deployment(
                EnvironmentDependency(deployment.id, environment.project_id, environment.id),
                now=now,
            )
        except (DomainError, TransitionViolation) as error:
            raise self._unavailable() from error

        await self._deployments.add(deployment)
        if not await self._environments.save(updated_environment):
            raise HubApplicationError(
                "preview_environment_changed",
                "Preview environment changed during deployment scheduling",
                kind="conflict",
            )
        await self._outbox.schedule(application_deploy(deployment.id, deployment.generation))
        return PreviewDeploymentScheduleResult(
            deployment_id=deployment.id,
            environment_id=environment.id,
            build_id=build.id,
            generation=deployment.generation,
        )

    @staticmethod
    def _unavailable() -> HubApplicationError:
        return HubApplicationError(
            "preview_deployment_unavailable",
            "Preview deployment is no longer available for execution",
            kind="conflict",
        )
