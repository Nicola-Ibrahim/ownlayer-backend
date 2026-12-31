"""Request durable cleanup for one Hub-managed deployment."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.delivery import ApplicationDeploymentRepository
from hub.application.interfaces.environments import EnvironmentInstanceRepository
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.application_deployment import (
    ApplicationDeploymentExecutionStrategy,
    ApplicationDeploymentStatus,
)
from hub.domain.errors import TransitionViolation
from ownlayer_contracts.delivery import (
    application_deploy,
    workflow_application_deploy,
)


class ApplicationDeploymentDeletionRequested(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    deployment_id: UUID
    status: ApplicationDeploymentStatus
    generation: int


class DeleteApplicationDeploymentCommand(
    BaseModel, Command[ApplicationDeploymentDeletionRequested]
):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.deployments.delete", resource="deployment"
    )

    project_id: UUID
    deployment_id: UUID


@command_handler(DeleteApplicationDeploymentCommand)
class DeleteApplicationDeploymentHandler:
    def __init__(
        self,
        repository: ApplicationDeploymentRepository,
        environments: EnvironmentInstanceRepository,
        outbox: TransactionalOutbox,
    ) -> None:
        self._repository = repository
        self._environments = environments
        self._outbox = outbox

    async def execute(
        self, command: DeleteApplicationDeploymentCommand
    ) -> ApplicationDeploymentDeletionRequested:
        deployment = await self._repository.get(
            project_id=command.project_id,
            deployment_id=command.deployment_id,
        )
        if deployment is None:
            raise HubApplicationError(
                "deployment_not_found", "Deployment was not found", kind="not_found"
            )
        if deployment.project_environment_id is not None or deployment.environment_id is None:
            raise HubApplicationError(
                "persistent_release_delete_requires_explicit_action",
                "Persistent releases require a separately authorized destructive operation",
                kind="conflict",
            )
        environment = await self._environments.get(
            project_id=deployment.project_id,
            instance_id=deployment.environment_id,
        )
        if (
            environment is None
            or environment.project_id != deployment.project_id
            or deployment.id not in environment.deployment_ids
        ):
            raise HubApplicationError(
                "deployment_not_found", "Deployment was not found", kind="not_found"
            )
        now = await self._repository.current_time()
        try:
            updated_environment = environment.request_deployment_removal(
                deployment_id=deployment.id,
                now=now,
            )
        except TransitionViolation as error:
            raise HubApplicationError(
                "deployment_environment_conflict",
                error.message,
                kind="conflict",
            ) from error

        if deployment.status not in {
            ApplicationDeploymentStatus.DELETING,
            ApplicationDeploymentStatus.DELETED,
        }:
            deployment = deployment.request_deletion(now=now)
            if not await self._repository.save(deployment):
                raise HubApplicationError(
                    "deployment_changed",
                    "Deployment state changed; retry the operation",
                    kind="conflict",
                )
            await self._outbox.schedule(
                (
                    workflow_application_deploy(deployment.id, deployment.generation, version=None)
                    if deployment.execution_strategy
                    is ApplicationDeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
                    else application_deploy(deployment.id, deployment.generation)
                ),
                available_at=now,
            )
        if updated_environment is not environment and not await self._environments.save(
            updated_environment
        ):
            raise HubApplicationError(
                "environment_changed",
                "Environment changed while removing its deployment",
                kind="conflict",
            )
        return ApplicationDeploymentDeletionRequested(
            deployment_id=deployment.id,
            status=deployment.status,
            generation=deployment.generation,
        )
