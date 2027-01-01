"""Request durable cleanup for one project-owned environment instance."""

from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.delivery import (
    ApplicationDeploymentRepository,
    ImageBuildRepository,
)
from hub.application.interfaces.environments import EnvironmentInstanceRepository
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.interfaces.resources import ResourceRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.application_deployment import (
    ApplicationDeploymentExecutionStrategy,
    ApplicationDeploymentStatus,
)
from hub.domain.delivery.image_build import ImageBuildStatus
from hub.domain.environments.instance import EnvironmentInstanceStatus
from hub.domain.errors import TransitionViolation
from hub.domain.resources.resource import ResourceStatus
from ownlayer_contracts.delivery import (
    application_deploy,
    workflow_application_deploy,
)
from ownlayer_contracts.resources import (
    resource_operation,
)


class EnvironmentCleanupRequested(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    environment_id: UUID
    status: EnvironmentInstanceStatus
    generation: int


class DeleteEnvironmentInstanceCommand(BaseModel, Command[EnvironmentCleanupRequested]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="environments.instances.delete", resource="environment_instance"
    )

    project_id: UUID
    instance_id: UUID


class RequestEnvironmentCleanupCommand(BaseModel, Command[EnvironmentCleanupRequested]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="environments.instances.cleanup", mode="internal"
    )

    project_id: UUID
    instance_id: UUID


@command_handler(DeleteEnvironmentInstanceCommand)
class DeleteEnvironmentInstanceHandler:
    def __init__(
        self,
        environments: EnvironmentInstanceRepository,
        builds: ImageBuildRepository,
        resources: ResourceRepository,
        deployments: ApplicationDeploymentRepository,
        outbox: TransactionalOutbox,
    ) -> None:
        self._environments = environments
        self._builds = builds
        self._resources = resources
        self._outbox = outbox
        self._deployments = deployments

    async def execute(
        self, command: DeleteEnvironmentInstanceCommand
    ) -> EnvironmentCleanupRequested:
        instance = await self._environments.get(
            project_id=command.project_id, instance_id=command.instance_id
        )
        if instance is None:
            raise HubApplicationError(
                "environment_instance_not_found",
                "Environment instance was not found",
                kind="not_found",
            )
        if instance.build_id is not None:
            if instance.source_repository_id is None:
                raise HubApplicationError(
                    "environment_build_invalid",
                    "Environment build source is unavailable",
                    kind="conflict",
                )
            build = await self._builds.get(
                project_id=instance.project_id,
                repository_id=instance.source_repository_id,
                build_id=instance.build_id,
            )
            if build is None:
                raise HubApplicationError(
                    "environment_build_not_found",
                    "Environment build was not found",
                    kind="not_found",
                )
            if (
                build.project_id != instance.project_id
                or build.repository_id != instance.source_repository_id
                or build.source_revision != instance.source_revision
            ):
                raise HubApplicationError(
                    "environment_build_not_found",
                    "Environment build was not found",
                    kind="not_found",
                )
            if build.status in {ImageBuildStatus.QUEUED, ImageBuildStatus.RUNNING}:
                now = await self._builds.current_time()
                cancelled = build.cancel(generation=build.generation, now=now)
                if not await self._builds.save(cancelled):
                    raise HubApplicationError(
                        "build_changed", "Build state changed; retry the operation", kind="conflict"
                    )
        now = await self._environments.current_time()
        try:
            updated = instance.request_cleanup(now=now)
        except TransitionViolation as error:
            raise HubApplicationError(
                "environment_cleanup_conflict", error.message, kind="conflict"
            ) from error

        for resource_id in instance.resource_ids:
            resource = await self._resources.get_for_update(
                resource_id=resource_id, project_id=instance.project_id
            )
            if (
                resource.project_id != instance.project_id
                or resource.environment_id != instance.definition_id
            ):
                raise HubApplicationError(
                    "environment_instance_not_found",
                    "Environment instance was not found",
                    kind="not_found",
                )
            if resource.status is ResourceStatus.DELETED:
                updated = updated.confirm_resource_cleanup(
                    generation=updated.generation,
                    resource_id=resource_id,
                    project_id=instance.project_id,
                    environment_id=instance.id,
                    absent=True,
                    now=now,
                )
                continue
            existing = await self._resources.load_deletion_operation(
                resource_id=resource.id,
                resource_generation=resource.deletion_generation,
            )
            deleting_resource, operation, enqueue = resource.request_deletion_operation(
                existing,
                operation_id=uuid4(),
                now=now,
            )
            if enqueue:
                await self._resources.save_deletion(deleting_resource, operation)
                await self._outbox.schedule(
                    resource_operation(operation.id), available_at=operation.next_attempt_at
                )

        for deployment_id in instance.deployment_ids:
            deployment = await self._deployments.get(
                project_id=instance.project_id, deployment_id=deployment_id
            )
            if deployment is None:
                raise HubApplicationError(
                    "environment_instance_not_found",
                    "Environment instance was not found",
                    kind="not_found",
                )
            if (
                deployment.project_id != instance.project_id
                or deployment.environment_id != instance.id
            ):
                raise HubApplicationError(
                    "environment_instance_not_found",
                    "Environment instance was not found",
                    kind="not_found",
                )
            if deployment.status is ApplicationDeploymentStatus.DELETED:
                updated = updated.confirm_deployment_cleanup(
                    generation=updated.generation,
                    deployment_id=deployment_id,
                    project_id=instance.project_id,
                    environment_id=instance.id,
                    absent=True,
                    now=now,
                )
                continue
            if deployment.status is not ApplicationDeploymentStatus.DELETING:
                deleting_deployment = deployment.request_deletion(now=now)
                if not await self._deployments.save(deleting_deployment):
                    raise HubApplicationError(
                        "deployment_changed",
                        "Deployment state changed; retry the operation",
                        kind="conflict",
                    )
                await self._outbox.schedule(
                    (
                        workflow_application_deploy(
                            deleting_deployment.id, deleting_deployment.generation, version=None
                        )
                        if deleting_deployment.execution_strategy
                        is ApplicationDeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
                        else application_deploy(
                            deleting_deployment.id, deleting_deployment.generation
                        )
                    ),
                    available_at=now,
                )

        if updated != instance and not await self._environments.save(updated):
            raise HubApplicationError(
                "environment_changed",
                "Environment state changed; retry the operation",
                kind="conflict",
            )
        return EnvironmentCleanupRequested(
            environment_id=updated.id,
            status=updated.status,
            generation=updated.generation,
        )


@command_handler(RequestEnvironmentCleanupCommand)
class RequestEnvironmentCleanupHandler:
    def __init__(self, delete_instance: DeleteEnvironmentInstanceHandler) -> None:
        self._delete_instance = delete_instance

    async def execute(
        self, command: RequestEnvironmentCleanupCommand
    ) -> EnvironmentCleanupRequested:
        return await self._delete_instance.execute(
            DeleteEnvironmentInstanceCommand(
                project_id=command.project_id,
                instance_id=command.instance_id,
            )
        )
