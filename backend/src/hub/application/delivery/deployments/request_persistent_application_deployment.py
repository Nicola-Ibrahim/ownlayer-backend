"""Request a customer-owned deployment into a persistent project environment."""

from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.delivery.deployments.request_preview_application_deployment import (
    ApplicationDeploymentAccepted,
    application_deployment_accepted,
)
from hub.application.interfaces.delivery import (
    ApplicationDeploymentRepository,
    ImageBuildRepository,
)
from hub.application.interfaces.onboarding import ProjectOnboardingRepository
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.interfaces.projects import ProjectRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.application_deployment import (
    ApplicationDeployment,
    ApplicationDeploymentExecutionStrategy,
)
from hub.domain.errors import DomainError
from hub.domain.hosting.onboarding import ProjectOnboardingStage
from hub.domain.projects.environment import EnvironmentLifetime
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from ownlayer_contracts.delivery import (
    application_deploy,
    workflow_application_deploy,
)


class RequestPersistentApplicationDeploymentCommand(
    BaseModel, Command[ApplicationDeploymentAccepted]
):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.deployments.request", resource="repository"
    )

    project_id: UUID
    build_id: UUID
    environment_id: UUID
    idempotency_key: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")


@command_handler(RequestPersistentApplicationDeploymentCommand)
class RequestPersistentApplicationDeploymentHandler:
    def __init__(
        self,
        projects: ProjectRepository,
        builds: ImageBuildRepository,
        deployments: ApplicationDeploymentRepository,
        outbox: TransactionalOutbox,
        onboardings: ProjectOnboardingRepository,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self._projects = projects
        self._builds = builds
        self._deployments = deployments
        self._outbox = outbox
        self._onboardings = onboardings
        self._principal = principal

    async def execute(
        self, command: RequestPersistentApplicationDeploymentCommand
    ) -> ApplicationDeploymentAccepted:
        existing = await self._deployments.find_idempotent_request(
            project_id=command.project_id,
            requester_id=self._principal.user_id,
            kind="persistent",
            key=command.idempotency_key,
        )
        if existing is not None:
            self._require_matching_request(existing.deployment, command)
            return application_deployment_accepted(existing.deployment, replayed=True)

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
        build = await self._builds.get_in_project(
            project_id=command.project_id, build_id=command.build_id
        )
        if build is None:
            raise HubApplicationError("build_not_found", "Build was not found", kind="not_found")
        if build.service_id is None:
            raise HubApplicationError(
                "service_build_required",
                "Persistent deployments require a build created for a service",
                kind="conflict",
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
            deployment = ApplicationDeployment.request_customer_workflow(
                deployment_id=uuid4(), environment=environment, build=build, now=now
            )
        except DomainError as error:
            raise HubApplicationError(
                "deployment_not_eligible", error.message, kind="conflict"
            ) from error
        persisted = await self._deployments.add_idempotent_request(
            deployment=deployment,
            requester_id=self._principal.user_id,
            kind="persistent",
            key=command.idempotency_key,
        )
        if persisted.replayed:
            self._require_matching_request(persisted.deployment, command)
            return application_deployment_accepted(persisted.deployment, replayed=True)
        await self._outbox.schedule(
            (
                workflow_application_deploy(
                    persisted.deployment.id, persisted.deployment.generation, version=None
                )
                if persisted.deployment.execution_strategy
                is ApplicationDeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
                else application_deploy(persisted.deployment.id, persisted.deployment.generation)
            ),
            available_at=now,
        )
        return application_deployment_accepted(persisted.deployment)

    @staticmethod
    def _require_matching_request(
        deployment: ApplicationDeployment, command: RequestPersistentApplicationDeploymentCommand
    ) -> None:
        if (
            deployment.project_id != command.project_id
            or deployment.build_id != command.build_id
            or deployment.project_environment_id != command.environment_id
        ):
            raise HubApplicationError(
                "idempotency_conflict",
                "Idempotency key was already used for a different deployment request",
                kind="conflict",
            )
