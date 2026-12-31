"""Resolve validated deployment environment inputs from Backend business state."""

from typing import ClassVar, Literal, cast

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.delivery import ApplicationDeploymentRepository
from hub.application.interfaces.environments import EnvironmentInstanceRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.application_deployment import (
    ApplicationDeploymentExecutionStrategy,
    ApplicationDeploymentStatus,
)
from hub.domain.environments.instance import EnvironmentInstanceStatus
from ownlayer_contracts.delivery import (
    DeploymentEndpointContext,
    DeploymentRuntimeContext,
    DeploymentRuntimeContextRequest,
    DeploymentRuntimeVariableContext,
)


class GetDeploymentRuntimeContextCommand(BaseModel, Command[DeploymentRuntimeContext]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.deployments.execution_context", mode="internal"
    )

    request: DeploymentRuntimeContextRequest


@command_handler(GetDeploymentRuntimeContextCommand)
class GetDeploymentRuntimeContextHandler:
    def __init__(
        self,
        deployments: ApplicationDeploymentRepository,
        environments: EnvironmentInstanceRepository,
    ) -> None:
        self._deployments = deployments
        self._environments = environments

    async def execute(
        self, command: GetDeploymentRuntimeContextCommand
    ) -> DeploymentRuntimeContext:
        request = command.request
        deployment = await self._deployments.get_for_execution_context(
            deployment_id=request.deployment_id
        )
        if (
            deployment is None
            or deployment.generation != request.generation
            or deployment.status
            not in {
                ApplicationDeploymentStatus.REQUESTED,
                ApplicationDeploymentStatus.DEPLOYING,
                ApplicationDeploymentStatus.VERIFYING,
                ApplicationDeploymentStatus.DELETING,
            }
            or deployment.execution_strategy
            is not ApplicationDeploymentExecutionStrategy.HUB_MANAGED
            or deployment.environment_id is None
            or deployment.target_id is None
        ):
            raise self._unavailable()

        environment = await self._environments.get(
            project_id=deployment.project_id,
            instance_id=deployment.environment_id,
        )
        if environment is None or deployment.id not in environment.deployment_ids:
            raise self._unavailable()

        variables: list[DeploymentRuntimeVariableContext] = []
        database_version = None
        if deployment.status is not ApplicationDeploymentStatus.DELETING:
            if (
                environment.status is not EnvironmentInstanceStatus.PREPARING
                or environment.ready_resource_ids != frozenset(environment.resource_ids)
            ):
                raise self._unavailable()

            dependencies = {
                (item.kind, item.version) for item in deployment.specification.dependencies
            }
            expected_dependencies = (
                {("postgres", environment.database_version)}
                if environment.database_version is not None
                else set()
            )
            if dependencies != expected_dependencies or (
                environment.database_version is not None and len(environment.resource_ids) != 1
            ):
                raise self._unavailable()

            database_version = environment.database_version
            for variable in deployment.specification.environment:
                reference = variable.secret_reference
                if reference is None:
                    assert variable.public_value is not None
                    variables.append(
                        DeploymentRuntimeVariableContext(
                            name=variable.name,
                            public_value=variable.public_value,
                        )
                    )
                elif (
                    variable.name != "DATABASE_URL"
                    or environment.database_version is None
                    or reference.id not in environment.ready_resource_ids
                ):
                    raise self._unavailable()
                else:
                    variables.append(
                        DeploymentRuntimeVariableContext(
                            name=variable.name,
                            resource_id=reference.id,
                        )
                    )
            if bool(environment.database_version) != any(
                item.resource_id is not None for item in variables
            ):
                raise self._unavailable()

        return DeploymentRuntimeContext(
            deployment_id=deployment.id,
            project_id=deployment.project_id,
            environment_id=environment.id,
            repository_id=deployment.repository_id,
            build_id=deployment.build_id,
            generation=deployment.generation,
            version=deployment.version,
            attempt=deployment.attempts,
            status=cast(
                Literal["deploying", "verifying", "deleting"],
                (
                    "deploying"
                    if deployment.status is ApplicationDeploymentStatus.REQUESTED
                    else deployment.status.value
                ),
            ),
            target_id=deployment.target_id,
            image_registry=deployment.artifact.registry,
            image_repository=deployment.artifact.image_repository,
            image_digest=deployment.artifact.digest,
            source_commit_sha=deployment.artifact.source_revision.commit_sha,
            configuration_digest=deployment.artifact.configuration_digest,
            service_name=deployment.specification.service_name,
            port=deployment.specification.port,
            cpu_millis=deployment.specification.resources.cpu_millis,
            memory_bytes=deployment.specification.resources.memory_bytes,
            health_path=deployment.specification.health_check.path,
            health_timeout_seconds=deployment.specification.health_check.timeout_seconds,
            endpoint=(
                None
                if deployment.endpoint is None
                else DeploymentEndpointContext(
                    url=deployment.endpoint.url,
                    routing_reference=deployment.endpoint.routing_reference,
                )
            ),
            database_version=database_version,
            variables=tuple(variables),
        )

    @staticmethod
    def _unavailable() -> HubApplicationError:
        return HubApplicationError(
            "deployment_runtime_context_unavailable",
            "Deployment runtime inputs are not available",
            kind="conflict",
        )
