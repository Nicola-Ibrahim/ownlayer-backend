"""Request a deployment of a successful build into its preview environment."""

from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.delivery import (
    ApplicationDeploymentRepository,
    ImageBuildRepository,
)
from hub.application.interfaces.environments import EnvironmentInstanceRepository
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.interfaces.projects import ProjectRepository
from hub.application.resources.catalog import ApprovedResourceCatalog
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.application_deployment import (
    ApplicationDeployment,
    ApplicationDeploymentExecutionStrategy,
    ApplicationDeploymentStatus,
)
from hub.domain.delivery.image_build import ImageBuild
from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DatabaseDependency,
    DeploymentSpecification,
    RuntimeVariable,
    SecretReference,
)
from hub.domain.delivery.target import ApplicationDeploymentTarget
from hub.domain.environments.instance import (
    EnvironmentDependency,
    EnvironmentInstanceStatus,
)
from hub.domain.resources.target import TargetCapability
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from ownlayer_contracts.delivery import (
    application_deploy,
    workflow_application_deploy,
)


class ApplicationDeploymentAccepted(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    deployment_id: UUID
    environment_id: UUID
    build_id: UUID
    status: ApplicationDeploymentStatus
    generation: int
    replayed: bool = False


def application_deployment_accepted(
    deployment: ApplicationDeployment, *, replayed: bool = False
) -> ApplicationDeploymentAccepted:
    environment_id = deployment.project_environment_id or deployment.environment_id
    if environment_id is None:
        raise ValueError("Accepted deployment is missing its environment identity.")
    return ApplicationDeploymentAccepted(
        deployment_id=deployment.id,
        environment_id=environment_id,
        build_id=deployment.build_id,
        status=deployment.status,
        generation=deployment.generation,
        replayed=replayed,
    )


class ApplicationDeploymentVariableInput(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    name: str = Field(pattern=r"^[A-Z_][A-Z0-9_]{0,127}$")
    public_value: str = Field(max_length=4096, repr=False)

    @model_validator(mode="after")
    def reject_control_characters(self) -> ApplicationDeploymentVariableInput:
        if any(ord(character) < 32 or ord(character) == 127 for character in self.public_value):
            raise ValueError("Public environment values cannot contain control characters")
        return self


class RequestPreviewApplicationDeploymentCommand(BaseModel, Command[ApplicationDeploymentAccepted]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.deployments.request", resource="repository"
    )

    project_id: UUID
    build_id: UUID
    environment_id: UUID
    target_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,99}$")
    service_name: str = Field(min_length=1, max_length=63)
    port: int = Field(ge=1, le=65535)
    health_check_path: str = Field(min_length=1, max_length=1024)
    health_check_timeout_seconds: int = Field(default=5, ge=1, le=120)
    cpu_millis: int = Field(gt=0)
    memory_bytes: int = Field(gt=0)
    environment: tuple[ApplicationDeploymentVariableInput, ...] = ()
    idempotency_key: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")

    @model_validator(mode="after")
    def require_unique_environment_names(self) -> RequestPreviewApplicationDeploymentCommand:
        if len({variable.name for variable in self.environment}) != len(self.environment):
            raise ValueError("Deployment environment variable names must be unique")
        return self


@command_handler(RequestPreviewApplicationDeploymentCommand)
class RequestPreviewApplicationDeploymentHandler:
    def __init__(
        self,
        builds: ImageBuildRepository,
        deployments: ApplicationDeploymentRepository,
        environments: EnvironmentInstanceRepository,
        projects: ProjectRepository,
        outbox: TransactionalOutbox,
        catalog: ApprovedResourceCatalog,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self._builds = builds
        self._deployments = deployments
        self._environments = environments
        self._projects = projects
        self._outbox = outbox
        self._catalog = catalog
        self._principal = principal

    async def execute(
        self, command: RequestPreviewApplicationDeploymentCommand
    ) -> ApplicationDeploymentAccepted:
        existing = await self._deployments.find_idempotent_request(
            project_id=command.project_id,
            requester_id=self._principal.user_id,
            kind="preview",
            key=command.idempotency_key,
        )
        if existing is not None:
            build = await self._builds.get_in_project(
                project_id=command.project_id, build_id=command.build_id
            )
            if build is None:
                raise HubApplicationError(
                    "build_not_found", "Build was not found", kind="not_found"
                )
            self._require_matching_request(existing.deployment, build, command)
            return application_deployment_accepted(existing.deployment, replayed=True)

        project = await self._projects.get(command.project_id)
        if project is None:
            raise HubApplicationError(
                "project_not_found", "Project was not found", kind="not_found"
            )
        build = await self._builds.get_in_project(
            project_id=command.project_id, build_id=command.build_id
        )
        if build is None:
            raise HubApplicationError("build_not_found", "Build was not found", kind="not_found")
        instance = await self._environments.get(
            project_id=command.project_id,
            instance_id=command.environment_id,
        )
        if instance is None:
            raise HubApplicationError(
                "environment_instance_not_found",
                "Environment instance was not found",
                kind="not_found",
            )
        definition = next(
            (
                environment
                for environment in project.environments
                if environment.id == instance.definition_id
            ),
            None,
        )
        if definition is None:
            raise HubApplicationError(
                "environment_definition_not_found",
                "Environment definition was not found",
                kind="not_found",
            )
        if (
            instance.status
            not in {
                EnvironmentInstanceStatus.REQUESTED,
                EnvironmentInstanceStatus.PREPARING,
                EnvironmentInstanceStatus.READY,
            }
            or instance.source_repository_id != build.repository_id
            or instance.source_revision != build.source_revision
            or (instance.build_id is not None and instance.build_id != build.id)
            or (instance.build_id is not None and not instance.build_ready)
            or (instance.status is EnvironmentInstanceStatus.READY and instance.deployment_ids)
        ):
            raise HubApplicationError(
                "environment_source_mismatch",
                "Build does not match the requested environment source",
                kind="conflict",
            )
        if instance.ready_resource_ids != frozenset(instance.resource_ids):
            raise HubApplicationError(
                "environment_dependencies_not_ready",
                "Environment dependencies must be ready before deployment",
                kind="conflict",
            )
        target = self._catalog.require_target(command.target_id)
        target.require(TargetCapability.CONTAINER_DEPLOYMENT)
        now = await self._deployments.current_time()
        if now >= instance.expires_at:
            raise HubApplicationError(
                "environment_instance_expired",
                "Expired environment instances cannot accept deployments",
                kind="conflict",
            )
        lifetime_hours = max(1, int((instance.expires_at - now).total_seconds() // 3600))
        service_configuration = build.service_configuration
        if service_configuration is None:
            service_name = command.service_name
            port = command.port
            health_check = ApplicationHealthCheck(
                command.health_check_path,
                timeout_seconds=command.health_check_timeout_seconds,
            )
            resources = ApplicationResources(command.cpu_millis, command.memory_bytes)
            runtime_variables = tuple(
                RuntimeVariable(name=variable.name, public_value=variable.public_value)
                for variable in command.environment
            )
            dependencies: tuple[DatabaseDependency, ...] = ()
            preview_lifetime_hours = lifetime_hours
        else:
            if not service_configuration.preview_enabled:
                raise HubApplicationError(
                    "service_preview_disabled",
                    "Preview deployments are disabled for this service",
                    kind="conflict",
                )
            if command.environment:
                raise HubApplicationError(
                    "service_environment_managed",
                    "Runtime variables for a configured service must be managed on the service",
                    kind="invalid",
                )
            if (
                service_configuration.target_id is not None
                and service_configuration.target_id != target.id
            ):
                raise HubApplicationError(
                    "service_target_mismatch",
                    "Service is configured for a different deployment target",
                    kind="conflict",
                )
            service_dependencies = service_configuration.dependencies
            instance_dependency = (
                (DatabaseDependency("postgres", instance.database_version),)
                if instance.database_version is not None
                else ()
            )
            if service_dependencies != instance_dependency:
                raise HubApplicationError(
                    "service_dependency_mismatch",
                    "Preview dependencies do not match the service configuration",
                    kind="conflict",
                )
            runtime_variables = service_configuration.environment
            dependencies = service_dependencies
            service_name = service_configuration.service_name
            port = service_configuration.port
            health_check = service_configuration.health_check
            resources = service_configuration.resources
            preview_lifetime_hours = min(
                lifetime_hours,
                service_configuration.preview_lifetime_hours or lifetime_hours,
            )
        if instance.database_version is not None:
            if any(variable.name == "DATABASE_URL" for variable in runtime_variables):
                raise HubApplicationError(
                    "deployment_environment_conflict",
                    "DATABASE_URL is reserved for the configured PostgreSQL dependency",
                    kind="invalid",
                )
            resource_id = instance.resource_ids[0]
            if service_configuration is None:
                dependencies = (DatabaseDependency("postgres", instance.database_version),)
            else:
                runtime_variables = tuple(
                    variable for variable in runtime_variables if variable.name != "DATABASE_URL"
                )
            runtime_variables = (
                *runtime_variables,
                RuntimeVariable(
                    name="DATABASE_URL",
                    secret_reference=SecretReference(resource_id),
                ),
            )
        specification = DeploymentSpecification(
            service_name=service_name,
            dockerfile=build.dockerfile_path,
            build_context=build.build_context,
            port=port,
            health_check=health_check,
            resources=resources,
            dependencies=dependencies,
            environment=runtime_variables,
            preview_enabled=True,
            preview_lifetime_hours=min(720, preview_lifetime_hours),
            target_id=target.id,
        )
        if (
            specification.resources.cpu_millis > target.capacity.cpu_millis
            or specification.resources.memory_bytes > target.capacity.memory_bytes
        ):
            raise HubApplicationError(
                "deployment_capacity_exceeded",
                "Requested workload exceeds the approved target capacity",
                kind="invalid",
            )
        capacity = await self._deployments.lock_capacity(
            target_id=target.id,
            capacity=target.capacity,
        )
        # A concurrent request may have committed while this transaction waited
        # for shared capacity. Resolve it before rejecting the already-owned capacity.
        existing = await self._deployments.find_idempotent_request(
            project_id=command.project_id,
            requester_id=self._principal.user_id,
            kind="preview",
            key=command.idempotency_key,
        )
        if existing is not None:
            self._require_matching_request(existing.deployment, build, command)
            return application_deployment_accepted(existing.deployment, replayed=True)
        capacity.require_available(specification.resources)
        deployment = ApplicationDeployment.request(
            deployment_id=uuid4(),
            environment_id=instance.id,
            environment_project_id=instance.project_id,
            build=build,
            target=ApplicationDeploymentTarget(
                id=target.id,
                name=target.name,
                maximum_resources=target.capacity.resources,
                maximum_cpu_millis=target.capacity.cpu_millis,
                maximum_memory_bytes=target.capacity.memory_bytes,
                maximum_storage_bytes=target.capacity.storage_bytes,
                available=target.available,
            ),
            specification=specification,
            now=now,
        )
        assert deployment.environment_id is not None
        updated_instance = instance.include_deployment(
            EnvironmentDependency(
                id=deployment.id,
                project_id=deployment.project_id,
                environment_id=deployment.environment_id,
            ),
            now=now,
        )
        if instance.status is EnvironmentInstanceStatus.REQUESTED:
            updated_instance = updated_instance.start_preparation(
                generation=instance.generation,
                now=now,
            )
        persisted = await self._deployments.add_idempotent_request(
            deployment=deployment,
            requester_id=self._principal.user_id,
            kind="preview",
            key=command.idempotency_key,
        )
        if persisted.replayed:
            self._require_matching_request(persisted.deployment, build, command)
            return application_deployment_accepted(persisted.deployment, replayed=True)
        if not await self._environments.save(updated_instance):
            raise HubApplicationError(
                "environment_changed",
                "Environment state changed; retry the operation",
                kind="conflict",
            )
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
        deployment: ApplicationDeployment,
        build: ImageBuild,
        command: RequestPreviewApplicationDeploymentCommand,
    ) -> None:
        environment_id = deployment.environment_id or deployment.project_environment_id
        specification = deployment.specification
        matches = (
            deployment.project_id == command.project_id
            and deployment.build_id == command.build_id
            and environment_id == command.environment_id
            and specification.target_id == command.target_id
        )
        if build.service_configuration is None:
            public_variables = tuple(
                sorted(
                    (item.name, item.public_value)
                    for item in specification.environment
                    if item.public_value is not None
                )
            )
            requested_variables = tuple(
                sorted((item.name, item.public_value) for item in command.environment)
            )
            matches = (
                matches
                and specification.service_name == command.service_name
                and specification.port == command.port
                and specification.health_check.path == command.health_check_path
                and specification.health_check.timeout_seconds
                == command.health_check_timeout_seconds
                and specification.resources.cpu_millis == command.cpu_millis
                and specification.resources.memory_bytes == command.memory_bytes
                and public_variables == requested_variables
            )
        elif command.environment:
            matches = False
        if not matches:
            raise HubApplicationError(
                "idempotency_conflict",
                "Idempotency key was already used for a different deployment request",
                kind="conflict",
            )
