"""Resolve immutable input for customer-owned deployment workflow operations."""

from typing import ClassVar, Literal, cast

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.delivery import ApplicationDeploymentRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.application_deployment import (
    ApplicationDeploymentExecutionStrategy,
    ApplicationDeploymentStatus,
)
from ownlayer_contracts.delivery import (
    CustomerWorkflowDeploymentContext,
    CustomerWorkflowDeploymentContextRequest,
)


class GetCustomerWorkflowDeploymentContextCommand(
    BaseModel, Command[CustomerWorkflowDeploymentContext]
):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.deployments.execution_context", mode="internal"
    )

    request: CustomerWorkflowDeploymentContextRequest


@command_handler(GetCustomerWorkflowDeploymentContextCommand)
class GetCustomerWorkflowDeploymentContextHandler:
    def __init__(self, deployments: ApplicationDeploymentRepository) -> None:
        self._deployments = deployments

    async def execute(
        self, command: GetCustomerWorkflowDeploymentContextCommand
    ) -> CustomerWorkflowDeploymentContext:
        request = command.request
        deployment = await self._deployments.get_for_execution_context(
            deployment_id=request.deployment_id
        )
        if (
            deployment is None
            or deployment.generation != request.generation
            or deployment.execution_strategy
            is not ApplicationDeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
            or deployment.project_environment_id is None
            or deployment.status
            not in {
                ApplicationDeploymentStatus.REQUESTED,
                ApplicationDeploymentStatus.DEPLOYING,
                ApplicationDeploymentStatus.VERIFYING,
            }
        ):
            raise HubApplicationError(
                "customer_deployment_context_unavailable",
                "Customer deployment workflow inputs are unavailable",
                kind="conflict",
            )
        return CustomerWorkflowDeploymentContext(
            deployment_id=deployment.id,
            project_id=deployment.project_id,
            repository_id=deployment.repository_id,
            build_id=deployment.build_id,
            project_environment_id=deployment.project_environment_id,
            generation=deployment.generation,
            version=deployment.version,
            attempt=deployment.attempts,
            status=cast(
                Literal["requested", "deploying", "verifying"],
                (
                    "requested"
                    if deployment.status is ApplicationDeploymentStatus.REQUESTED
                    else deployment.status.value
                ),
            ),
            source_commit_sha=deployment.artifact.source_revision.commit_sha,
            configuration_digest=deployment.artifact.configuration_digest,
            image_digest=deployment.artifact.digest,
            service_name=deployment.specification.service_name,
            external_workflow_run_id=None,
        )
