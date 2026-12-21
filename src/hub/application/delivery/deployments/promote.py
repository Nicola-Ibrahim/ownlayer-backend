"""Promote the exact successful development artifact into production."""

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
from hub.domain.delivery.deployment import (
    Deployment,
    DeploymentExecutionStrategy,
    DeploymentStatus,
)
from hub.domain.errors import DomainError
from hub.domain.hosting.onboarding import ProjectOnboardingStage
from hub.domain.projects.environment import EnvironmentLifetime
from shared.mediator import AuthorizationMetadata, Command, command_handler


class PromoteDeploymentCommand(BaseModel, Command[DeploymentAccepted]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.deployments.promote", resource="deployment"
    )

    project_id: UUID
    deployment_id: UUID
    production_environment_id: UUID


@command_handler(PromoteDeploymentCommand)
class PromoteDeploymentHandler:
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

    async def execute(self, command: PromoteDeploymentCommand) -> DeploymentAccepted:
        project = await self._projects.get(command.project_id)
        if project is None:
            raise HubApplicationError(
                "project_not_found", "Project was not found", kind="not_found"
            )
        onboarding = await self._onboardings.get(project_id=command.project_id)
        if (
            onboarding is None
            or onboarding.stage is not ProjectOnboardingStage.DELIVERY_CONFIGURED
            or onboarding.configuration_head_commit_sha is None
        ):
            raise HubApplicationError(
                "customer_delivery_not_configured",
                "Configure the approved customer delivery workflow before promoting",
                kind="conflict",
            )
        source = await self._deployments.get(
            project_id=command.project_id,
            deployment_id=command.deployment_id,
        )
        if source is None:
            raise HubApplicationError(
                "deployment_not_found", "Deployment was not found", kind="not_found"
            )
        source_environment = next(
            (item for item in project.environments if item.id == source.project_environment_id),
            None,
        )
        production_environment = next(
            (item for item in project.environments if item.id == command.production_environment_id),
            None,
        )
        if (
            source.status is not DeploymentStatus.READY
            or source.execution_strategy is not DeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
            or source_environment is None
            or source_environment.name.value != "development"
            or source_environment.lifetime is not EnvironmentLifetime.PERSISTENT
            or production_environment is None
            or production_environment.name.value != "production"
            or production_environment.lifetime is not EnvironmentLifetime.PERSISTENT
            or source.project_id != command.project_id
            or source.project_environment_id == production_environment.id
        ):
            raise HubApplicationError(
                "deployment_not_promotable",
                "Only a ready development deployment can be promoted to production",
                kind="conflict",
            )
        build = await self._builds.get(
            project_id=source.project_id,
            repository_id=source.repository_id,
            build_id=source.build_id,
        )
        if (
            build is None
            or build.deployable_artifact is None
            or build.deployable_artifact != source.artifact
            or build.service_id is None
            or build.service_configuration != source.specification
            or build.repository_id != source.repository_id
            or build.project_id != source.project_id
        ):
            raise HubApplicationError(
                "deployment_artifact_unavailable",
                "The successful immutable development artifact is unavailable",
                kind="conflict",
            )
        now = await self._deployments.current_time()
        try:
            deployment = Deployment.request_customer_workflow(
                deployment_id=uuid4(),
                environment=production_environment,
                build=build,
                now=now,
            )
        except DomainError as error:
            raise HubApplicationError(
                "deployment_not_promotable", error.message, kind="conflict"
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
            environment_id=command.production_environment_id,
            build_id=build.id,
            status=DeploymentStatus.REQUESTED,
            generation=deployment.generation,
        )
