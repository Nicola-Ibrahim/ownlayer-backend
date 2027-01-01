"""Apply a fenced customer workflow observation to Backend-owned deployment state."""

from typing import ClassVar

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.delivery import (
    ApplicationDeploymentRepository,
    ImageBuildRepository,
)
from hub.application.interfaces.services import ServiceRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.application_deployment import (
    ApplicationDeploymentExecutionStrategy,
    ApplicationDeploymentStatus,
    ApplicationEndpoint,
)
from hub.domain.errors import DomainError
from hub.domain.services.active_release import ActiveServiceRelease
from ownlayer_contracts.delivery import (
    CustomerWorkflowDeploymentResultMessage,
)


class CustomerWorkflowDeploymentApplied(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    applied: bool


class CompleteCustomerWorkflowDeploymentCommand(
    BaseModel, Command[CustomerWorkflowDeploymentApplied]
):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.deployments.execution.complete", mode="internal"
    )

    message: CustomerWorkflowDeploymentResultMessage


@command_handler(CompleteCustomerWorkflowDeploymentCommand)
class CompleteCustomerWorkflowDeploymentHandler:
    def __init__(
        self,
        deployments: ApplicationDeploymentRepository,
        builds: ImageBuildRepository,
        services: ServiceRepository,
    ) -> None:
        self._deployments = deployments
        self._builds = builds
        self._services = services

    async def execute(
        self, command: CompleteCustomerWorkflowDeploymentCommand
    ) -> CustomerWorkflowDeploymentApplied:
        message = command.message
        deployment = await self._deployments.get_for_execution_context(
            deployment_id=message.deployment_id
        )
        if (
            deployment is None
            or deployment.project_id != message.project_id
            or deployment.project_environment_id != message.project_environment_id
            or deployment.execution_strategy
            is not ApplicationDeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
            or deployment.generation != message.generation
            or deployment.version != message.expected_version
        ):
            return CustomerWorkflowDeploymentApplied(applied=False)
        now = message.observed_at
        try:
            updated = deployment
            if deployment.status is ApplicationDeploymentStatus.REQUESTED:
                updated = deployment.start_external(generation=message.generation, now=now)
            active_release = None
            if message.status == "succeeded":
                if updated.status is ApplicationDeploymentStatus.DEPLOYING:
                    assert message.endpoint is not None
                    updated = updated.record_external_endpoint(
                        endpoint=ApplicationEndpoint(
                            message.endpoint.url, message.endpoint.routing_reference
                        ),
                        now=now,
                    )
                updated = updated.verify_external_health(healthy=True, now=now)
                build = await self._builds.get_in_project(
                    project_id=deployment.project_id, build_id=deployment.build_id
                )
                if build is None or build.service_id is None:
                    raise HubApplicationError(
                        "deployment_service_missing",
                        "Deployment service identity is unavailable",
                        kind="conflict",
                    )
                active_release = ActiveServiceRelease.verify(
                    deployment=updated, service_id=build.service_id
                )
                current = await self._services.list_active_releases(
                    project_id=updated.project_id, service_ids=(build.service_id,)
                )
                existing = next(
                    (
                        release
                        for release in current
                        if release.environment_id == updated.project_environment_id
                    ),
                    None,
                )
                if not active_release.supersedes(existing):
                    active_release = None
            elif message.status == "failed":
                updated = updated.fail_external(
                    failure_code=message.failure_code or "customer_workflow_failed", now=now
                )
            else:
                if (
                    deployment.status is not ApplicationDeploymentStatus.REQUESTED
                    and updated.status
                    in {
                        ApplicationDeploymentStatus.DEPLOYING,
                        ApplicationDeploymentStatus.VERIFYING,
                    }
                ):
                    updated = updated.continue_external_observation(now=now)
        except DomainError as error:
            raise HubApplicationError(
                "customer_deployment_result_invalid",
                "Customer deployment result is incompatible with current state",
                kind="invalid",
            ) from error

        if not await self._deployments.save(updated):
            return CustomerWorkflowDeploymentApplied(applied=False)
        if active_release is not None:
            await self._services.activate_release(active_release)
        return CustomerWorkflowDeploymentApplied(applied=True)
