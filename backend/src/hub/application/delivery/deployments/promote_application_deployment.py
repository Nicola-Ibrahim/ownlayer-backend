"""Promote the exact successful development artifact into production."""

import hashlib
import json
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
    ApplicationDeploymentStatus,
)
from hub.domain.errors import DomainError
from hub.domain.hosting.onboarding import ProjectOnboardingStage
from hub.domain.projects.environment import EnvironmentLifetime
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from ownlayer_contracts.delivery import (
    application_deploy,
    workflow_application_deploy,
)


class PromoteApplicationDeploymentCommand(BaseModel, Command[ApplicationDeploymentAccepted]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.deployments.promote", resource="deployment"
    )

    project_id: UUID
    deployment_id: UUID
    production_environment_id: UUID
    idempotency_key: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")


def _promotion_fingerprint(command: PromoteApplicationDeploymentCommand) -> str:
    payload = command.model_dump(mode="json", exclude={"idempotency_key"})
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _require_matching_fingerprint(actual: str | None, expected: str) -> None:
    if actual != expected:
        raise HubApplicationError(
            "idempotency_conflict",
            "Idempotency key was already used for a different promotion request",
            kind="conflict",
        )


@command_handler(PromoteApplicationDeploymentCommand)
class PromoteApplicationDeploymentHandler:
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
        self, command: PromoteApplicationDeploymentCommand
    ) -> ApplicationDeploymentAccepted:
        fingerprint = _promotion_fingerprint(command)
        existing = await self._deployments.find_idempotent_request(
            project_id=command.project_id,
            requester_id=self._principal.user_id,
            kind="promotion",
            key=command.idempotency_key,
        )
        if existing is not None:
            _require_matching_fingerprint(existing.request_fingerprint, fingerprint)
            return application_deployment_accepted(existing.deployment, replayed=True)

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
            source.status is not ApplicationDeploymentStatus.READY
            or source.execution_strategy
            is not ApplicationDeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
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
            deployment = ApplicationDeployment.request_customer_workflow(
                deployment_id=uuid4(),
                environment=production_environment,
                build=build,
                now=now,
            )
        except DomainError as error:
            raise HubApplicationError(
                "deployment_not_promotable", error.message, kind="conflict"
            ) from error
        persisted = await self._deployments.add_idempotent_request(
            deployment=deployment,
            requester_id=self._principal.user_id,
            kind="promotion",
            key=command.idempotency_key,
            request_fingerprint=fingerprint,
        )
        if persisted.replayed:
            _require_matching_fingerprint(persisted.request_fingerprint, fingerprint)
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
