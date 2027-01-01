"""Apply a fenced Worker deployment observation to Backend-owned business state."""

from typing import ClassVar

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.delivery import ApplicationDeploymentRepository
from hub.application.interfaces.environments import EnvironmentInstanceRepository
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.application_deployment import ApplicationEndpoint
from hub.domain.environments.instance import EnvironmentInstanceStatus
from hub.domain.errors import DomainError
from ownlayer_contracts.delivery import DeploymentExecutionResultMessage, application_deploy


class DeploymentExecutionApplied(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    applied: bool


class CompleteDeploymentExecutionCommand(BaseModel, Command[DeploymentExecutionApplied]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.deployments.execution.complete", mode="internal"
    )

    message: DeploymentExecutionResultMessage


@command_handler(CompleteDeploymentExecutionCommand)
class CompleteDeploymentExecutionHandler:
    def __init__(
        self,
        deployments: ApplicationDeploymentRepository,
        environments: EnvironmentInstanceRepository,
        outbox: TransactionalOutbox,
    ) -> None:
        self._deployments = deployments
        self._environments = environments
        self._outbox = outbox

    async def execute(
        self, command: CompleteDeploymentExecutionCommand
    ) -> DeploymentExecutionApplied:
        message = command.message
        deployment = await self._deployments.get(
            project_id=message.project_id,
            deployment_id=message.deployment_id,
        )
        if deployment is None:
            raise HubApplicationError(
                "application_deployment_not_found",
                "Deployment was not found",
                kind="not_found",
            )
        if (
            deployment.generation != message.generation
            or deployment.version != message.expected_version
            or deployment.environment_id != message.environment_id
        ):
            return DeploymentExecutionApplied(applied=False)

        try:
            updated = deployment.apply_execution_observation(
                generation=message.generation,
                expected_version=message.expected_version,
                operation=message.operation,
                outcome=message.outcome,
                attempt=message.attempt,
                started_at=message.started_at,
                completed_at=message.completed_at,
                endpoint=(
                    None
                    if message.endpoint is None
                    else ApplicationEndpoint(
                        message.endpoint.url, message.endpoint.routing_reference
                    )
                ),
                healthy=message.healthy,
                provider_absent=message.provider_absent,
                failure_code=message.failure_code,
            )
        except DomainError as error:
            raise HubApplicationError(
                "deployment_execution_result_invalid",
                "Deployment result is incompatible with current state",
                kind="invalid",
            ) from error

        environment = None
        if updated.status.value == "ready":
            environment = await self._environments.get(
                project_id=updated.project_id,
                instance_id=message.environment_id,
            )
            if environment is None or environment.status is not EnvironmentInstanceStatus.PREPARING:
                raise HubApplicationError(
                    "deployment_environment_stale",
                    "Deployment environment is no longer preparing",
                    kind="conflict",
                )
            environment = environment.confirm_deployment_ready(
                generation=environment.generation,
                deployment_id=updated.id,
                project_id=updated.project_id,
                environment_id=environment.id,
                now=message.completed_at,
            )
        elif updated.status.value == "deleted":
            environment = await self._environments.get(
                project_id=updated.project_id,
                instance_id=message.environment_id,
            )
            if environment is not None and (
                message.deployment_id in environment.pending_deployment_cleanup_ids
            ):
                environment = environment.confirm_deployment_cleanup(
                    generation=environment.generation,
                    deployment_id=updated.id,
                    project_id=updated.project_id,
                    environment_id=environment.id,
                    absent=True,
                    now=message.completed_at,
                )

        if not await self._deployments.save_execution_result(
            updated, log_content=message.log_content
        ):
            raise HubApplicationError(
                "deployment_execution_result_stale",
                "Deployment changed while applying the provider result",
                kind="conflict",
            )
        if environment is not None and not await self._environments.save(environment):
            raise HubApplicationError(
                "deployment_environment_stale",
                "Deployment environment changed while applying the provider result",
                kind="conflict",
            )
        if updated.status.value in {"verifying", "deleting"}:
            await self._outbox.schedule(
                application_deploy(updated.id, updated.generation),
                available_at=message.completed_at,
            )
        return DeploymentExecutionApplied(applied=True)
