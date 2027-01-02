"""Accept a pull-request preview and durably schedule its immutable source build."""

from datetime import datetime, timedelta
from typing import ClassVar, Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.delivery import (
    ImageBuildRepository,
)
from hub.application.interfaces.environments import (
    EnvironmentInstanceRepository,
)
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.interfaces.projects import ProjectRepository
from hub.application.interfaces.source_control import (
    GitHubRepositoryReader,
    SourceControlQueries,
)
from hub.application.resources.catalog import ApprovedResourceCatalog
from hub.application.resources.request_resource_provisioning import (
    RequestResourceProvisioningCommand,
    ResourceRequestInput,
    ResourceRequestOperation,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.connections.connection_access import (
    get_repository_provider_access,
)
from hub.domain.delivery.image_build import (
    ImageBuild,
    ImageBuildExecutionStrategy,
    ImageBuildStatus,
)
from hub.domain.delivery.source_revision import SourceRevision
from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DatabaseDependency,
    DeploymentSpecification,
    RuntimeVariable,
    SecretReference,
)
from hub.domain.environments.instance import (
    EnvironmentDependency,
    EnvironmentInstance,
    EnvironmentInstanceStatus,
)
from hub.domain.projects.environment import EnvironmentLifetime
from hub.domain.resources.target import TargetCapability
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from ownlayer_contracts.delivery import (
    image_build,
    workflow_image_build,
)


class PreviewEnvironmentAccepted(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    environment_id: UUID
    build_id: UUID
    pull_request_number: int
    source_commit_sha: str
    build_status: ImageBuildStatus
    build_generation: int
    status: EnvironmentInstanceStatus
    expires_at: datetime


class ResolvedPreviewSource(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    pull_request_number: int
    state: Literal["open", "closed"]
    head_commit_sha: str


class PreviewDeploymentVariable(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    name: str = Field(pattern=r"^[A-Z_][A-Z0-9_]{0,127}$")
    public_value: str = Field(max_length=4096, repr=False)

    @model_validator(mode="after")
    def reject_control_characters(self) -> PreviewDeploymentVariable:
        if any(ord(character) < 32 or ord(character) == 127 for character in self.public_value):
            raise ValueError("Public environment values cannot contain control characters")
        return self


class PreviewDeploymentInput(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    target_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,99}$")
    service_name: str = Field(min_length=1, max_length=63)
    port: int = Field(ge=1, le=65535)
    health_check_path: str = Field(min_length=1, max_length=1024)
    health_check_timeout_seconds: int = Field(default=5, ge=1, le=120)
    cpu_millis: int = Field(gt=0)
    memory_bytes: int = Field(gt=0)
    environment: tuple[PreviewDeploymentVariable, ...] = ()

    @model_validator(mode="after")
    def require_unique_environment_names(self) -> PreviewDeploymentInput:
        if len({item.name for item in self.environment}) != len(self.environment):
            raise ValueError("Deployment environment variable names must be unique")
        return self


class RequestPreviewEnvironmentCommand(BaseModel, Command[PreviewEnvironmentAccepted]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="environments.previews.request", resource="repository"
    )

    project_id: UUID
    repository_id: UUID
    environment_definition_id: UUID
    pull_request_number: int = Field(gt=0)
    build_target_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,99}$")
    dockerfile_path: str = Field(default="Dockerfile", min_length=1, max_length=255)
    build_context: str = Field(default=".", min_length=1, max_length=255)
    architecture: Literal["linux_amd64", "linux_arm64"] = "linux_amd64"
    database_version: str | None = Field(default=None, pattern=r"^[0-9]{1,3}(?:\.[0-9]{1,3})?$")
    deployment: PreviewDeploymentInput | None = None


@command_handler(RequestPreviewEnvironmentCommand)
class RequestPreviewEnvironmentHandler:
    def __init__(
        self,
        queries: SourceControlQueries,
        github: GitHubRepositoryReader,
        acceptance: PreviewEnvironmentAcceptance,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self._queries = queries
        self._github = github
        self._acceptance = acceptance
        self._principal = principal

    async def execute(
        self, command: RequestPreviewEnvironmentCommand
    ) -> PreviewEnvironmentAccepted:
        access = await get_repository_provider_access(
            self._queries, project_id=command.project_id, repository_id=command.repository_id
        )
        pull_request = await self._github.get_pull_request(
            access.installation, access.slug, command.pull_request_number
        )
        source = ResolvedPreviewSource(
            pull_request_number=pull_request.number,
            state=pull_request.state,
            head_commit_sha=pull_request.head_commit_sha,
        )
        return await self._acceptance.accept(command, source, actor_id=self._principal.user_id)


class PreviewEnvironmentAcceptance:
    """Apply preview, optional resource and build acceptance atomically."""

    def __init__(
        self,
        projects: ProjectRepository,
        environments: EnvironmentInstanceRepository,
        builds: ImageBuildRepository,
        outbox: TransactionalOutbox,
        resource_request: ResourceRequestOperation,
        catalog: ApprovedResourceCatalog,
    ) -> None:
        self._projects = projects
        self._environments = environments
        self._builds = builds
        self._outbox = outbox
        self._resource_request = resource_request
        self._catalog = catalog

    async def accept(
        self,
        command: RequestPreviewEnvironmentCommand,
        provider_result: ResolvedPreviewSource,
        *,
        actor_id: UUID,
    ) -> PreviewEnvironmentAccepted:
        if provider_result.pull_request_number != command.pull_request_number:
            raise HubApplicationError(
                "pull_request_not_found",
                "The resolved pull request does not match the request",
                kind="not_found",
            )
        project = await self._projects.get_for_update(command.project_id)
        if project is None:
            raise HubApplicationError(
                "project_not_found", "Project was not found", kind="not_found"
            )
        definition = next(
            (item for item in project.environments if item.id == command.environment_definition_id),
            None,
        )
        if definition is None:
            raise HubApplicationError(
                "environment_definition_not_found",
                "Environment definition was not found",
                kind="not_found",
            )
        if definition.lifetime is not EnvironmentLifetime.EPHEMERAL:
            raise HubApplicationError(
                "persistent_environment_preview_unsupported",
                "Persistent environments cannot be used for expiring pull request previews",
                kind="conflict",
            )
        assert definition.maximum_lifetime_seconds is not None
        source_revision = SourceRevision(provider_result.head_commit_sha)
        instance_id = self._environment_id(command, source_revision)
        build_id = uuid5(instance_id, "immutable-source-build")
        existing_instance = await self._environments.get(
            project_id=command.project_id,
            instance_id=instance_id,
        )
        if existing_instance is None:
            legacy_candidates = tuple(
                instance
                for instance in await self._environments.preview_instances_for_pull_request(
                    project_id=command.project_id,
                    repository_id=command.repository_id,
                    pull_request_number=command.pull_request_number,
                )
                if instance.project_id == command.project_id
                and instance.source_revision == source_revision
            )
            if len(legacy_candidates) > 1:
                raise HubApplicationError(
                    "preview_request_conflict",
                    "Multiple existing previews match this pull request revision",
                    kind="conflict",
                )
            if legacy_candidates:
                existing_instance = legacy_candidates[0]
        existing_build_id = (
            existing_instance.build_id if existing_instance is not None else build_id
        )
        existing_build = (
            await self._builds.get(
                project_id=command.project_id,
                repository_id=command.repository_id,
                build_id=existing_build_id,
            )
            if existing_build_id is not None
            else None
        )
        if existing_instance is not None or existing_build is not None:
            if (
                existing_instance is None
                or existing_build is None
                or existing_instance.definition_id != definition.id
                or existing_instance.build_id != existing_build.id
                or existing_instance.owner_id != actor_id
                or existing_instance.source_repository_id != command.repository_id
                or existing_instance.database_version != command.database_version
                or existing_instance.deployment_specification
                != self._deployment_specification(
                    command,
                    resource_id=(
                        existing_instance.resource_ids[0]
                        if existing_instance.resource_ids
                        else None
                    ),
                    now=existing_instance.created_at,
                    expires_at=existing_instance.expires_at,
                )
                or existing_build.dockerfile_path != command.dockerfile_path
                or existing_build.build_context != command.build_context
                or existing_build.architecture != command.architecture
                or existing_build.target_id != command.build_target_id
            ):
                raise HubApplicationError(
                    "preview_request_conflict",
                    "This preview identity already has different deployment inputs",
                    kind="conflict",
                )
            return PreviewEnvironmentAccepted(
                environment_id=existing_instance.id,
                build_id=existing_build.id,
                pull_request_number=command.pull_request_number,
                source_commit_sha=existing_build.source_revision.commit_sha,
                build_status=existing_build.status,
                build_generation=existing_build.generation,
                status=existing_instance.status,
                expires_at=existing_instance.expires_at,
            )

        if provider_result.state != "open":
            raise HubApplicationError(
                "pull_request_not_open",
                "Only an open pull request can create a preview environment",
                kind="conflict",
            )

        target = self._catalog.require_target(command.build_target_id)
        target.require(TargetCapability.IMAGE_BUILD)
        capacity = await self._builds.lock_build_capacity(
            target_id=target.id,
            capacity=target.capacity,
        )
        capacity.require_available()
        now = await self._builds.current_time()
        resource_dependencies: tuple[EnvironmentDependency, ...] = ()
        effective_lifetime_seconds = definition.maximum_lifetime_seconds
        if command.database_version is not None:
            option = self._catalog.require_preview_option(version=command.database_version)
            if command.deployment is not None and option.target_id != command.deployment.target_id:
                raise HubApplicationError(
                    "deployment_dependency_target_unavailable",
                    "The preview database and deployment must use the same infrastructure target",
                    kind="invalid",
                )
            effective_lifetime_seconds = min(
                effective_lifetime_seconds,
                option.max_lifetime_seconds,
            )
            database = await self._resource_request.execute(
                RequestResourceProvisioningCommand(
                    project_id=command.project_id,
                    request=ResourceRequestInput(
                        environment_id=definition.id,
                        display_name=f"preview-{command.pull_request_number}-postgres",
                        template_id=option.template_id,
                        version=option.version,
                        target_id=option.target_id,
                        size_id=option.size.id,
                        ttl_seconds=effective_lifetime_seconds,
                    ),
                    idempotency_key=(f"preview:{instance_id}:postgres:{command.database_version}"),
                ),
                actor_id=actor_id,
            )
            resource_dependencies = (
                EnvironmentDependency(
                    id=database.resource_id,
                    project_id=command.project_id,
                    environment_id=instance_id,
                ),
            )
        expires_at = now + timedelta(seconds=effective_lifetime_seconds)
        instance = EnvironmentInstance.request(
            instance_id=instance_id,
            project_id=command.project_id,
            definition=definition,
            owner_id=actor_id,
            source_repository_id=command.repository_id,
            source_revision=source_revision,
            build_id=build_id,
            pull_request_number=command.pull_request_number,
            database_version=command.database_version,
            resources=resource_dependencies,
            deployments=(),
            now=now,
            expires_at=expires_at,
            deployment_specification=self._deployment_specification(
                command,
                resource_id=(resource_dependencies[0].id if resource_dependencies else None),
                now=now,
                expires_at=expires_at,
            ),
        )
        build = ImageBuild.accept(
            build_id=build_id,
            project_id=command.project_id,
            repository_id=command.repository_id,
            target=target,
            source_revision=source_revision,
            architecture=command.architecture,
            dockerfile_path=command.dockerfile_path,
            build_context=command.build_context,
            now=now,
        )
        await self._builds.add(build)
        await self._environments.add(instance)
        await self._outbox.schedule(
            (
                workflow_image_build(build.id, build.generation, version=None)
                if build.execution_strategy is ImageBuildExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
                else image_build(build.id, build.generation)
            ),
            available_at=now,
        )
        return PreviewEnvironmentAccepted(
            environment_id=instance.id,
            build_id=build.id,
            pull_request_number=command.pull_request_number,
            source_commit_sha=build.source_revision.commit_sha,
            build_status=build.status,
            build_generation=build.generation,
            status=instance.status,
            expires_at=instance.expires_at,
        )

    @staticmethod
    def _environment_id(
        command: RequestPreviewEnvironmentCommand, source_revision: SourceRevision
    ) -> UUID:
        return uuid5(
            NAMESPACE_URL,
            f"devhub-preview:{command.project_id}:{command.repository_id}:"
            f"{command.pull_request_number}:{source_revision.commit_sha}",
        )

    def _deployment_specification(
        self,
        command: RequestPreviewEnvironmentCommand,
        *,
        resource_id: UUID | None,
        now: datetime,
        expires_at: datetime,
    ) -> DeploymentSpecification | None:
        deployment = command.deployment
        if deployment is None:
            return None
        target = self._catalog.require_target(deployment.target_id)
        target.require(TargetCapability.CONTAINER_DEPLOYMENT)
        if (
            deployment.cpu_millis > target.capacity.cpu_millis
            or deployment.memory_bytes > target.capacity.memory_bytes
        ):
            raise HubApplicationError(
                "deployment_capacity_exceeded",
                "Requested workload exceeds the approved target capacity",
                kind="invalid",
            )
        variables = tuple(
            RuntimeVariable(name=item.name, public_value=item.public_value)
            for item in deployment.environment
        )
        dependencies: tuple[DatabaseDependency, ...] = ()
        if command.database_version is not None:
            if resource_id is None:
                raise HubApplicationError(
                    "preview_resource_missing",
                    "The configured database resource was not accepted",
                    kind="conflict",
                )
            if any(item.name == "DATABASE_URL" for item in deployment.environment):
                raise HubApplicationError(
                    "deployment_environment_conflict",
                    "DATABASE_URL is reserved for the configured PostgreSQL dependency",
                    kind="invalid",
                )
            dependencies = (DatabaseDependency("postgres", command.database_version),)
            variables = (
                *variables,
                RuntimeVariable(
                    name="DATABASE_URL",
                    secret_reference=SecretReference(resource_id),
                ),
            )
        lifetime_hours = max(1, int((expires_at - now).total_seconds() // 3600))
        return DeploymentSpecification(
            service_name=deployment.service_name,
            dockerfile=command.dockerfile_path,
            build_context=command.build_context,
            port=deployment.port,
            health_check=ApplicationHealthCheck(
                deployment.health_check_path,
                timeout_seconds=deployment.health_check_timeout_seconds,
            ),
            resources=ApplicationResources(deployment.cpu_millis, deployment.memory_bytes),
            dependencies=dependencies,
            environment=variables,
            preview_enabled=True,
            preview_lifetime_hours=min(720, lifetime_hours),
            target_id=target.id,
        )
