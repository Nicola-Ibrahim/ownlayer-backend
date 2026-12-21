"""Request a customer-owned deployment into a persistent project environment."""

from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from hub.application.delivery.deployments.request import DeploymentAccepted
from hub.application.interfaces.delivery import (
    BuildRepository,
    DeploymentRepository,
)
from hub.application.interfaces.onboarding import ProjectOnboardingRepository
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.interfaces.projects import ProjectRepository
from hub.application.messages.delivery import DeploymentExecutionRequested
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.deployment import Deployment, DeploymentStatus
from hub.domain.errors import DomainError
from hub.domain.hosting.onboarding import ProjectOnboardingStage
from hub.domain.projects.environment import EnvironmentLifetime
from shared.mediator import AuthorizationMetadata, Command, command_handler


class RequestPersistentDeploymentCommand(BaseModel, Command[DeploymentAccepted]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.deployments.request", resource="repository"
    )

    project_id: UUID
    repository_id: UUID
    service_id: UUID
    build_id: UUID
    environment_id: UUID


@command_handler(RequestPersistentDeploymentCommand)
class RequestPersistentDeploymentHandler:
    def __init__(
        self,
        projects: ProjectRepository,
        builds: BuildRepository,
        deployments: DeploymentRepository,
        outbox: TransactionalOutbox,
        onboardings: ProjectOnboardingRepository,
    ) -> None:
        self._projects = projects
        self._builds = builds
        self._deployments = deployments
        self._outbox = outbox
        self._onboardings = onboardings

    async def execute(self, command: RequestPersistentDeploymentCommand) -> DeploymentAccepted:
        project = await self._projects.get(command.project_id)
        if project is None:
            raise HubApplicationError(
                "project_not_found", "Project was not found", kind="not_found"
            )
        environment = next(
            (item for item in project.environments if item.id == command.environment_id), None
        )
        if environment is None:
            raise HubApplicationError(
                "environment_not_found", "Project environment was not found", kind="not_found"
            )
        build = await self._builds.get(
            project_id=command.project_id,
            repository_id=command.repository_id,
            build_id=command.build_id,
        )
        if build is None:
            raise HubApplicationError("build_not_found", "Build was not found", kind="not_found")
        if build.service_id != command.service_id:
            raise HubApplicationError(
                "build_service_mismatch", "Build does not belong to this service", kind="conflict"
            )
        if environment.lifetime is not EnvironmentLifetime.PERSISTENT:
            raise HubApplicationError(
                "persistent_environment_required",
                "Customer deployments require a persistent environment",
                kind="invalid",
            )
        if environment.name.value not in {"development", "production"}:
            raise HubApplicationError(
                "unsupported_deployment_environment",
                "Customer delivery supports development and production environments",
                kind="invalid",
            )
        onboarding = await self._onboardings.get(project_id=command.project_id)
        if (
            onboarding is None
            or onboarding.stage is not ProjectOnboardingStage.DELIVERY_CONFIGURED
            or onboarding.configuration_head_commit_sha is None
        ):
            raise HubApplicationError(
                "customer_delivery_not_configured",
                "Configure the approved customer delivery workflow before deploying",
                kind="conflict",
            )
        now = await self._deployments.current_time()
        try:
            deployment = Deployment.request_customer_workflow(
                deployment_id=uuid4(), environment=environment, build=build, now=now
            )
        except DomainError as error:
            raise HubApplicationError(
                "deployment_not_eligible", error.message, kind="conflict"
            ) from error
        await self._deployments.add(deployment)
        await self._outbox.schedule(
            DeploymentExecutionRequested(
                deployment.id, deployment.generation, deployment.execution_strategy
            ),
            available_at=now,
        )
        return DeploymentAccepted(
            deployment_id=deployment.id,
            environment_id=command.environment_id,
            build_id=build.id,
            status=DeploymentStatus.REQUESTED,
            generation=deployment.generation,
        )
