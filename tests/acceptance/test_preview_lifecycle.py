"""Exercise the complete preview use-case chain with deterministic provider fakes.

This verifies application orchestration and domain transitions. Live GitHub, Docker,
registry, and cloud behavior is covered separately and requires operator infrastructure.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from hub.application.delivery.deployments.complete_execution import (
    CompleteDeploymentExecutionCommand,
    CompleteDeploymentExecutionHandler,
)
from hub.application.delivery.image_builds.complete_execution import (
    CompleteImageBuildExecutionCommand,
    CompleteImageBuildExecutionHandler,
)
from hub.application.environments.delete_instance import (
    DeleteEnvironmentInstanceCommand,
    DeleteEnvironmentInstanceHandler,
)
from hub.application.environments.request_preview_environment import (
    PreviewDeploymentInput,
    PreviewEnvironmentAcceptance,
    RequestPreviewEnvironmentCommand,
    RequestPreviewEnvironmentHandler,
)
from hub.application.interfaces.delivery import (
    ApplicationDeploymentCapacity,
    GitHubPullRequest,
    ImageBuildCapacity,
)
from hub.application.interfaces.source_control import (
    GitHubInstallation,
    RepositoryProviderContext,
)
from hub.application.resources.catalog import ApprovedResourceCatalog, PostgresOption
from hub.application.resources.request_resource_provisioning import AcceptedResourceRequest
from hub.domain.delivery.application_deployment import (
    ApplicationDeployment,
    ApplicationDeploymentExecutionStrategy,
    ApplicationDeploymentStatus,
)
from hub.domain.delivery.image_build import ImageBuild
from hub.domain.delivery.target import ApplicationDeploymentTarget
from hub.domain.environments.instance import (
    EnvironmentDependency,
    EnvironmentInstance,
    EnvironmentInstanceStatus,
)
from hub.domain.projects.environment import EnvironmentName
from hub.domain.projects.project import Project, ProjectName
from hub.domain.resources.capacity import Capacity
from hub.domain.resources.resource import Resource, ResourceEndpoint, ResourceName, ResourceStatus
from hub.domain.resources.specification import DatabaseSpecification
from hub.domain.resources.target import (
    InfrastructureProvider,
    InfrastructureTarget,
    TargetCapability,
)
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.domain.source_control.repository import ConnectedRepository, RepositorySlug
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from ownlayer_contracts.delivery import (
    APPLICATION_DEPLOY_TOPIC,
    APPLICATION_DEPLOY_WORKFLOW_TOPIC,
    IMAGE_BUILD_TOPIC,
    IMAGE_BUILD_WORKFLOW_TOPIC,
    PREVIEW_DEPLOY_TOPIC,
    DeploymentEndpointContext,
    DeploymentExecutionResultMessage,
    ImageBuildExecutionContext,
    ImageBuildExecutionContextRequest,
    ImageBuildExecutionResultMessage,
    PreviewDeploymentScheduleResult,
    application_deploy,
    workflow_application_deploy,
)
from ownlayer_contracts.resources import (
    RESOURCE_OPERATION_TOPIC,
)
from worker.jobs.builds.build_image import BuildImageJob
from worker.jobs.builds.contracts import (
    ImageBuildExecutionContextReader,
    ImageBuildExecutionOutput,
    PublishedImage,
)
from worker.jobs.builds.execution_contracts import ImageBuildExecutionLease
from worker.jobs.deployments.contracts import (
    DeploymentRuntimeEnvironment,
)
from worker.jobs.deployments.execute import ExecuteDeploymentOperationJob
from worker.jobs.deployments.execution_contracts import DeploymentExecutionLease
from worker.jobs.deployments.preview import (
    DeployPreviewJob,
)
from worker.providers.github.contracts import GitHubSourceArchive

NOW = datetime(2026, 12, 12, 12, tzinfo=UTC)
COMMIT = "a" * 40
IMAGE_DIGEST = "sha256:" + "b" * 64


class PreviewScenario:
    """Stateful persistence fakes shared by the real application handlers."""

    def __init__(self) -> None:
        self.project_id, self.repository_id, self.user_id = uuid4(), uuid4(), uuid4()
        self.session_id = uuid4()
        self.definition_id = uuid4()
        self.resource_id = uuid4()
        self.installation_id = uuid4()
        self.build_target = InfrastructureTarget(
            "builder",
            "Isolated builder",
            InfrastructureProvider.DOCKER,
            frozenset({TargetCapability.IMAGE_BUILD}),
            True,
            "WORKER_BUILD_DOCKER_URL",
            Capacity(5, 8000, 8_000_000_000, 20_000_000_000),
        )
        self.runtime_target = InfrastructureTarget(
            "shared",
            "Database and workload target",
            InfrastructureProvider.DOCKER,
            frozenset({TargetCapability.CONTAINER_DEPLOYMENT, TargetCapability.POSTGRES_DATABASE}),
            True,
            "WORKER_DEPLOYMENT_DOCKER_URL",
            Capacity(10, 16000, 16_000_000_000, 20_000_000_000),
        )
        self.database_target = self.runtime_target
        self.catalog = ApprovedResourceCatalog(
            options=(
                PostgresOption(
                    version="16",
                    target_id=self.database_target.id,
                    requestable=True,
                    unavailable_reason=None,
                ),
            ),
            targets=(self.build_target, self.runtime_target),
        )
        self.project = Project.register(
            project_id=self.project_id,
            organization_id=uuid4(),
            name=ProjectName("preview-project"),
            environment_names=(EnvironmentName("preview"),),
            environment_ids=(self.definition_id,),
        )
        self.now = NOW
        self.clock_ticks = 0
        self.environment: EnvironmentInstance | None = None
        self.build = None
        self.deployment = None
        self.resource: Resource | None = None
        self.resource_operation = None
        self.build_scheduled: list[tuple] = []
        self.preview_scheduled: list[tuple] = []
        self.deployment_scheduled: list[tuple] = []
        self.resource_scheduled: list[tuple] = []

    def observed_at(self) -> datetime:
        self.clock_ticks += 1
        return self.now + timedelta(seconds=self.clock_ticks)

    async def get(self, project_id, **identifiers):
        if not identifiers:
            return self.project if project_id == self.project_id else None
        if "instance_id" in identifiers:
            environment = self.environment
            if environment is None or (project_id, identifiers["instance_id"]) != (
                environment.project_id,
                environment.id,
            ):
                return None

            return environment
        if "repository_id" in identifiers:
            build = self.build
            requested_build = (
                project_id,
                identifiers["repository_id"],
                identifiers["build_id"],
            )
            if build is None or requested_build != (
                build.project_id,
                build.repository_id,
                build.id,
            ):
                return None
            return build
        deployment = self.deployment
        if deployment is None or (project_id, identifiers["deployment_id"]) != (
            deployment.project_id,
            deployment.id,
        ):
            return None
        return deployment

    async def get_for_update(self, project_id):
        return self.project if project_id == self.project_id else None

    async def preview_instances_for_pull_request(
        self, *, project_id, repository_id, pull_request_number
    ):
        environment = self.environment
        if (
            environment is None
            or environment.project_id != project_id
            or environment.source_repository_id != repository_id
            or environment.pull_request_number != pull_request_number
            or environment.status is EnvironmentInstanceStatus.DELETED
        ):
            return ()
        return (environment,)

    async def get_repository_state(self, *, project_id, repository_id):
        assert (project_id, repository_id) == (self.project_id, self.repository_id)
        return ConnectedRepository(
            id=repository_id,
            project_id=project_id,
            connection_id=self.installation_id,
            provider=SourceControlProvider.GITHUB,
            provider_repository_id="123",
            slug=RepositorySlug("developers/preview-project"),
            web_url="https://github.com/developers/preview-project",
            default_branch="main",
        )

    async def get_repository_provider_context(self, *, project_id, repository_id):
        if (project_id, repository_id) != (self.project_id, self.repository_id):
            return None
        return RepositoryProviderContext(
            repository_slug="developers/preview-project",
            repository_connected=True,
            connector_connected=True,
            installation_id=456,
        )

    async def get_source_control_connection(self, *, project_id, connector_id):
        return SourceControlConnection(
            connector_id,
            project_id,
            SourceControlProvider.GITHUB,
            "developers",
            self.user_id,
            installation_id=456,
            account_id=789,
            github_user_id=987654,
            github_user_login="octocat",
        )

    async def get_installation(self, *, project_id, connector_id):
        return GitHubInstallation(installation_id=456)

    async def get_pull_request(self, _credential, _slug, number):
        assert number == 12
        return GitHubPullRequest(
            number=12,
            title="Add preview",
            state="open",
            head_branch="feature/preview",
            head_commit_sha=COMMIT,
            web_url="https://github.example.test/developers/preview-project/pull/12",
            created_at=NOW,
            updated_at=NOW,
        )

    async def current_time(self):
        return self.observed_at()

    async def lock_build_capacity(self, *, target_id, capacity):
        assert target_id == self.build_target.id
        return ImageBuildCapacity(active_builds=0, maximum_builds=capacity.resources)

    async def add(self, aggregate):
        if isinstance(aggregate, ImageBuild):
            self.build = aggregate
        elif isinstance(aggregate, EnvironmentInstance):
            self.environment = aggregate
        else:
            self.deployment = aggregate

    async def save(self, aggregate):
        if isinstance(aggregate, ImageBuild):
            if self.build is None or aggregate.id != self.build.id:
                return False
            self.build = aggregate
        elif isinstance(aggregate, EnvironmentInstance):
            return await self.save_environment(aggregate)
        else:
            return await self.save_deployment(aggregate)
        return True

    async def save_execution_result(self, build, *, build_log):
        del build_log
        return await self.save(build)

    async def schedule(self, message, *, available_at=None):
        if message.topic in {IMAGE_BUILD_TOPIC, IMAGE_BUILD_WORKFLOW_TOPIC}:
            self.build_scheduled.append(
                (UUID(message.payload["build_id"]), message.payload["generation"], available_at)
            )
        elif message.topic in {APPLICATION_DEPLOY_TOPIC, APPLICATION_DEPLOY_WORKFLOW_TOPIC}:
            self.deployment_scheduled.append(
                (
                    UUID(message.payload["deployment_id"]),
                    message.payload["generation"],
                    available_at,
                )
            )
        elif message.topic == RESOURCE_OPERATION_TOPIC:
            self.resource_scheduled.append((UUID(message.payload["operation_id"]), available_at))
        elif message.topic == PREVIEW_DEPLOY_TOPIC:
            self.preview_scheduled.append((message, available_at))
        else:
            raise AssertionError(f"Unexpected outbox message: {message!r}")

    async def save_environment(self, environment):
        if self.environment is None or environment.id != self.environment.id:
            return False
        self.environment = environment
        return True

    async def request_database(self, command):
        request = command.request
        option = self.catalog.require_option(
            template_id=request.template_id,
            version=request.version,
            target_id=request.target_id,
            size_id=request.size_id,
        )
        self.resource = Resource.request(
            resource_id=self.resource_id,
            project_id=command.project_id,
            environment_id=request.environment_id,
            owner_id=self.user_id,
            installation_id=self.installation_id,
            name=ResourceName(request.display_name),
            specification=DatabaseSpecification(
                template_id=option.template_id,
                version=option.version,
                target_id=option.target_id,
                size_id=option.size.id,
                cpu_millis=option.size.cpu_millis,
                memory_bytes=option.size.memory_bytes,
                storage_bytes=option.size.storage_bytes,
            ),
            now=self.now,
            ttl_seconds=request.ttl_seconds,
            max_lifetime_seconds=option.max_lifetime_seconds,
        )
        # Model a successful provider operation using the real Resource lifecycle.
        self.resource = self.resource.start_provisioning().confirm_provisioning(
            ResourceEndpoint("db.internal.example.test", 5432)
        )
        return AcceptedResourceRequest(
            resource_id=self.resource_id,
            operation_id=uuid4(),
            status="succeeded",
        )

    async def execute(self, command, *, actor_id):
        assert actor_id == self.user_id
        return await self.request_database(command)

    async def get_in_project_for_update(self, *, project_id, build_id):
        if self.build is None or (self.build.project_id, self.build.id) != (project_id, build_id):
            return None
        return self.build

    async def get_for_build(self, *, project_id, build_id):
        if (
            self.environment is None
            or self.environment.project_id != project_id
            or self.environment.build_id != build_id
        ):
            return None
        return self.environment

    async def accept(self, context):
        return self.build is not None and (self.build.id, self.build.generation) == (
            context.build_id,
            context.generation,
        )

    async def claim(self, *, build_id, generation, attempt, execution_strategy):
        if self.build is None or (self.build.id, self.build.generation) != (build_id, generation):
            return None
        return ImageBuildExecutionLease(
            build_id=build_id,
            project_id=self.build.project_id,
            generation=generation,
            expected_version=self.build.version,
            attempt=attempt,
            execution_strategy=execution_strategy,
            workflow_run_id=None,
            workflow_dispatch_started=False,
            claim_token=uuid4(),
            started_at=self.observed_at(),
        )

    async def heartbeat(self, _lease):
        return True

    async def finish(self, lease, *, outcome, **result):
        completed_at = self.observed_at()
        result.pop("retryable", None)
        message = ImageBuildExecutionResultMessage(
            build_id=lease.build_id,
            project_id=lease.project_id,
            generation=lease.generation,
            expected_version=lease.expected_version,
            attempt=lease.attempt,
            outcome=outcome,
            started_at=lease.started_at,
            completed_at=completed_at,
            **result,
        )
        handler = CompleteImageBuildExecutionHandler(self, self, self)
        await handler.execute(CompleteImageBuildExecutionCommand(message=message))
        return True

    async def recover_due(self, **_kwargs):
        return 0

    async def lock_capacity(self, *, target_id, capacity):
        assert target_id == self.runtime_target.id
        return ApplicationDeploymentCapacity(0, 0, 0, capacity)

    async def schedule_deployment(self, deployment_id, generation, *, available_at):
        self.deployment_scheduled.append((deployment_id, generation, available_at))

    async def save_deployment(self, deployment):
        if self.deployment is None or deployment.id != self.deployment.id:
            return False
        self.deployment = deployment
        return True

    async def get_resource_for_update(self, *, resource_id):
        assert self.resource is not None and resource_id == self.resource.id
        return self.resource

    async def load_deletion_operation(self, *, resource_id, resource_generation):
        if self.resource_operation is None:
            return None
        assert (resource_id, resource_generation) == (
            self.resource_operation.resource_id,
            self.resource_operation.resource_generation,
        )
        return self.resource_operation

    async def save_deletion(self, resource, operation):
        self.resource, self.resource_operation = resource, operation


class BackendPreviewSchedulerFake:
    def __init__(self, scenario: PreviewScenario) -> None:
        self._scenario = scenario

    async def schedule(self, *, project_id, environment_id, build_id):
        scenario = self._scenario
        environment = scenario.environment
        build = scenario.build
        if (
            environment is None
            or build is None
            or (project_id, environment_id, build_id)
            != (environment.project_id, environment.id, environment.build_id)
            or environment.source_repository_id != build.repository_id
            or environment.deployment_specification is None
            or environment.source_revision != build.source_revision
            or not environment.preview_deployment_is_ready
        ):
            raise AssertionError("Acceptance preview request does not match Backend state")
        now = scenario.observed_at()
        if now >= environment.expires_at:
            raise AssertionError("Acceptance preview environment is not ready")
        target = scenario.runtime_target
        capacity = await scenario.lock_capacity(target_id=target.id, capacity=target.capacity)
        capacity.require_available(environment.deployment_specification.resources)
        deployment = ApplicationDeployment.request(
            deployment_id=uuid4(),
            environment_id=environment.id,
            environment_project_id=environment.project_id,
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
            specification=environment.deployment_specification,
            now=now,
        )
        scenario.environment = environment.include_deployment(
            EnvironmentDependency(deployment.id, environment.project_id, environment.id), now=now
        )
        scenario.deployment = deployment
        await scenario.schedule(
            (
                workflow_application_deploy(deployment.id, deployment.generation)
                if (
                    deployment.execution_strategy
                    is ApplicationDeploymentExecutionStrategy.CUSTOMER_GITHUB_ACTIONS
                )
                else application_deploy(deployment.id, deployment.generation)
            ),
            available_at=now,
        )
        return PreviewDeploymentScheduleResult(
            deployment_id=deployment.id,
            environment_id=environment.id,
            build_id=build.id,
            generation=deployment.generation,
        )


class SourceProviderFake:
    async def source_archive(self, build):
        return GitHubSourceArchive(build.source_commit_sha, b"verified source archive")


class ImageBuilderFake:
    async def build_and_publish(self, build, _archive, _cancellation):
        return ImageBuildExecutionOutput(
            PublishedImage(
                "registry.example.test",
                f"projects/{build.project_id.hex}/repositories/{build.repository_id.hex}",
                IMAGE_DIGEST,
            ),
            "build completed",
        )


class DeploymentProviderFake:
    def __init__(self) -> None:
        self.deleted = False

    async def deploy(self, _deployment, runtime_environment):
        assert dict(runtime_environment.variables)["DATABASE_URL"].startswith("postgresql://")
        return DeploymentEndpointContext(
            url="https://preview.example.test", routing_reference="opaque-route"
        )

    async def healthy(self, _deployment):
        return True

    async def retire_superseded(self, _deployment):
        return True

    async def delete(self, _deployment):
        self.deleted = True
        return True

    async def logs(self, _deployment):
        return "application healthy"


class RuntimeEnvironmentFake:
    def __init__(self, scenario):
        self.scenario = scenario

    async def resolve(self, *, deployment_id, generation):
        assert isinstance(deployment_id, UUID)
        assert generation >= 1
        from ownlayer_contracts.delivery import (
            DeploymentEndpointContext,
            DeploymentRuntimeContext,
            DeploymentRuntimeVariableContext,
        )

        deployment = self.scenario.deployment
        status = (
            "deploying"
            if deployment.status is ApplicationDeploymentStatus.REQUESTED
            else deployment.status.value
        )
        endpoint = deployment.endpoint
        runtime_context = DeploymentRuntimeContext(
            deployment_id=deployment.id,
            project_id=deployment.project_id,
            environment_id=deployment.environment_id,
            repository_id=deployment.repository_id,
            build_id=deployment.build_id,
            generation=deployment.generation,
            version=deployment.version,
            attempt=deployment.attempts,
            status=status,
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
                if status != "verifying"
                else DeploymentEndpointContext(
                    url=endpoint.url, routing_reference=endpoint.routing_reference
                )
            ),
            database_version=None if status == "deleting" else "16",
            variables=(
                ()
                if status == "deleting"
                else (
                    DeploymentRuntimeVariableContext(name="LOG_LEVEL", public_value="info"),
                    DeploymentRuntimeVariableContext(
                        name="DATABASE_URL", resource_id=self.scenario.resource_id
                    ),
                )
            ),
        )
        variables = (
            ()
            if status == "deleting"
            else (
                ("LOG_LEVEL", "info"),
                ("DATABASE_URL", "postgresql://user:secret@db.internal/app"),
            )
        )
        return DeploymentRuntimeEnvironment(
            variables,
            execution_context=runtime_context,
        )


class ResourceDeletionRepositoryFake:
    def __init__(self, scenario):
        self.scenario = scenario

    async def get_for_update(self, *, resource_id, project_id, shared_lock=False):
        return await self.scenario.get_resource_for_update(resource_id=resource_id)

    async def load_deletion_operation(self, **kwargs):
        return await self.scenario.load_deletion_operation(**kwargs)

    async def save_deletion(self, resource, operation):
        await self.scenario.save_deletion(resource, operation)


class DeploymentResultRepositoryFake:
    def __init__(self, scenario):
        self.scenario = scenario

    async def get(self, *, project_id, deployment_id):
        deployment = self.scenario.deployment
        if deployment is None or (deployment.project_id, deployment.id) != (
            project_id,
            deployment_id,
        ):
            return None
        return deployment

    async def save_execution_result(self, deployment, *, log_content):
        self.scenario.deployment = deployment
        return True


class DeploymentEnvironmentRepositoryFake:
    def __init__(self, scenario):
        self.scenario = scenario

    async def get(self, *, project_id, instance_id):
        environment = self.scenario.environment
        if environment is None or (environment.project_id, environment.id) != (
            project_id,
            instance_id,
        ):
            return None
        return environment

    async def save(self, environment):
        self.scenario.environment = environment
        return True


class DeploymentOutboxFake:
    async def schedule(self, message, *, available_at=None):
        return


class DeploymentExecutionRepositoryFake:
    def __init__(self, scenario):
        self.scenario = scenario
        self.completed: set[tuple[UUID, int, int, str]] = set()

    async def claim(self, context):
        key = (context.deployment_id, context.generation, context.version, context.status)
        if key in self.completed:
            return None
        return DeploymentExecutionLease(
            deployment_id=context.deployment_id,
            project_id=context.project_id,
            environment_id=context.environment_id,
            generation=context.generation,
            expected_version=context.version,
            operation=context.status,
            attempt=context.attempt + 1,
            claim_token=uuid4(),
            started_at=self.scenario.observed_at(),
        )

    async def heartbeat(self, lease):
        return True

    async def finish(self, lease, **observation):
        message = DeploymentExecutionResultMessage(
            deployment_id=lease.deployment_id,
            project_id=lease.project_id,
            environment_id=lease.environment_id,
            generation=lease.generation,
            expected_version=lease.expected_version,
            attempt=lease.attempt,
            operation=lease.operation,
            started_at=lease.started_at,
            completed_at=self.scenario.observed_at(),
            **observation,
        )
        handler = CompleteDeploymentExecutionHandler(
            DeploymentResultRepositoryFake(self.scenario),
            DeploymentEnvironmentRepositoryFake(self.scenario),
            DeploymentOutboxFake(),
        )
        await handler.execute(CompleteDeploymentExecutionCommand(message=message))
        self.completed.add(
            (lease.deployment_id, lease.generation, lease.expected_version, lease.operation)
        )
        return True


class ScenarioBuildContextReader(ImageBuildExecutionContextReader):
    def __init__(self, scenario: PreviewScenario) -> None:
        self._scenario = scenario

    async def load(self, request: ImageBuildExecutionContextRequest) -> ImageBuildExecutionContext:
        build = self._scenario.build
        assert build is not None
        assert (request.build_id, request.generation) == (build.id, build.generation)
        return ImageBuildExecutionContext(
            build_id=build.id,
            project_id=build.project_id,
            repository_id=build.repository_id,
            generation=build.generation,
            version=build.version,
            attempt=build.attempts,
            source_commit_sha=build.source_revision.commit_sha,
            configuration_digest=build.configuration_digest,
            architecture=build.architecture,
            dockerfile_path=build.dockerfile_path,
            build_context=build.build_context,
            target_id=build.target_id,
            execution_strategy=build.execution_strategy.value,
            service_id=build.service_id,
            service_configuration_revision=build.service_configuration_revision,
            service_name=(
                None
                if build.service_configuration is None
                else build.service_configuration.service_name
            ),
        )


def test_pull_request_preview_build_database_deploy_health_and_cleanup():
    scenario = PreviewScenario()
    principal = AuthenticatedPrincipal(scenario.user_id, scenario.session_id)
    acceptance = PreviewEnvironmentAcceptance(
        scenario, scenario, scenario, scenario, scenario, scenario.catalog
    )

    class AcceptanceAccess:
        async def accept(self, command, source, *, actor_id):
            return await acceptance.accept(command, source, actor_id=actor_id)

    request_preview = RequestPreviewEnvironmentHandler(
        queries=scenario,
        github=scenario,
        acceptance=AcceptanceAccess(),
        principal=principal,
    )
    command = RequestPreviewEnvironmentCommand(
        project_id=scenario.project_id,
        repository_id=scenario.repository_id,
        environment_definition_id=scenario.definition_id,
        pull_request_number=12,
        build_target_id=scenario.build_target.id,
        database_version="16",
        deployment=PreviewDeploymentInput(
            target_id=scenario.runtime_target.id,
            service_name="preview-app",
            port=8000,
            health_check_path="/health",
            cpu_millis=500,
            memory_bytes=536870912,
            environment=(),
        ),
    )

    accepted = asyncio.run(request_preview.execute(command))
    assert accepted.source_commit_sha == COMMIT
    assert scenario.build_scheduled
    assert scenario.build_scheduled[0][0] == accepted.build_id
    assert scenario.environment is not None
    assert scenario.resource is not None
    assert scenario.resource.project_id == scenario.environment.project_id
    assert scenario.resource.environment_id == scenario.environment.definition_id
    assert scenario.resource.status is ResourceStatus.READY

    environment = scenario.environment.confirm_resource_ready(
        generation=scenario.environment.generation,
        resource_id=scenario.resource_id,
        project_id=scenario.project_id,
        environment_id=scenario.environment.id,
        now=scenario.observed_at(),
    )
    assert environment.ready_resource_ids == frozenset({scenario.resource_id})
    scenario.environment = environment

    build_worker = BuildImageJob(
        scenario,
        SourceProviderFake(),
        ImageBuilderFake(),
        ScenarioBuildContextReader(scenario),
    )
    assert asyncio.run(
        build_worker.execute(build_id=accepted.build_id, generation=accepted.build_generation)
    )
    assert scenario.build.artifact.digest == IMAGE_DIGEST
    assert scenario.environment.build_ready
    assert scenario.environment.preview_deployment_is_ready

    process_preview = DeployPreviewJob(BackendPreviewSchedulerFake(scenario))
    scheduled = asyncio.run(
        process_preview.execute(
            project_id=scenario.project_id,
            environment_id=accepted.environment_id,
            build_id=accepted.build_id,
        )
    )
    assert scheduled is None
    deployment = scenario.deployment
    assert deployment is not None
    assert len(scenario.deployment_scheduled) == 1
    scheduled_id, scheduled_generation, _available_at = scenario.deployment_scheduled[0]
    assert (scheduled_id, scheduled_generation) == (deployment.id, deployment.generation)

    provider = DeploymentProviderFake()
    deployment_worker = ExecuteDeploymentOperationJob(
        DeploymentExecutionRepositoryFake(scenario),
        provider,
        RuntimeEnvironmentFake(scenario),
    )
    assert asyncio.run(
        deployment_worker.execute(
            deployment_id=deployment.id,
            generation=deployment.generation,
        )
    )
    assert scenario.deployment.status is ApplicationDeploymentStatus.VERIFYING
    assert asyncio.run(
        deployment_worker.execute(
            deployment_id=deployment.id,
            generation=deployment.generation,
        )
    )
    assert scenario.deployment.status is ApplicationDeploymentStatus.READY
    assert scenario.environment.status is EnvironmentInstanceStatus.READY
    assert scenario.deployment.public_endpoint.url == "https://preview.example.test"

    cleanup = DeleteEnvironmentInstanceHandler(
        environments=scenario,
        builds=scenario,
        resources=ResourceDeletionRepositoryFake(scenario),
        deployments=scenario,
        outbox=scenario,
    )
    cleanup_result = asyncio.run(
        cleanup.execute(
            DeleteEnvironmentInstanceCommand(
                project_id=scenario.project_id,
                instance_id=accepted.environment_id,
            )
        )
    )
    assert cleanup_result.status is EnvironmentInstanceStatus.DELETING
    assert scenario.resource.status is ResourceStatus.DELETING
    assert scenario.deployment.status is ApplicationDeploymentStatus.DELETING
    assert len(scenario.resource_scheduled) == 1
    assert scenario.resource_scheduled[0][0] == scenario.resource_operation.id

    scenario.resource = scenario.resource.confirm_deletion(
        now=scenario.observed_at(),
        provider_absent=True,
        outstanding_provider_operations=False,
    )
    scenario.environment = scenario.environment.confirm_resource_cleanup(
        generation=scenario.environment.generation,
        resource_id=scenario.resource.id,
        project_id=scenario.project_id,
        environment_id=scenario.environment.id,
        absent=True,
        now=scenario.observed_at(),
    )
    assert scenario.environment.status is EnvironmentInstanceStatus.DELETING

    assert asyncio.run(
        deployment_worker.execute(
            deployment_id=deployment.id,
            generation=scenario.deployment.generation,
        )
    )
    assert provider.deleted
    assert scenario.deployment.status is ApplicationDeploymentStatus.DELETED
    assert scenario.environment.status is EnvironmentInstanceStatus.DELETED


def test_build_only_preview_reaches_ready_after_immutable_source_build():
    scenario = PreviewScenario()
    acceptance = PreviewEnvironmentAcceptance(
        scenario, scenario, scenario, scenario, scenario, scenario.catalog
    )

    class AcceptanceAccess:
        async def accept(self, command, source, *, actor_id):
            return await acceptance.accept(command, source, actor_id=actor_id)

    request_preview = RequestPreviewEnvironmentHandler(
        queries=scenario,
        github=scenario,
        acceptance=AcceptanceAccess(),
        principal=AuthenticatedPrincipal(scenario.user_id, scenario.session_id),
    )
    command = RequestPreviewEnvironmentCommand(
        project_id=scenario.project_id,
        repository_id=scenario.repository_id,
        environment_definition_id=scenario.definition_id,
        pull_request_number=12,
        build_target_id=scenario.build_target.id,
    )
    accepted = asyncio.run(request_preview.execute(command))

    assert scenario.environment is not None
    assert scenario.environment.deployment_specification is None
    worker = BuildImageJob(
        scenario,
        SourceProviderFake(),
        ImageBuilderFake(),
        ScenarioBuildContextReader(scenario),
    )
    assert asyncio.run(
        worker.execute(build_id=accepted.build_id, generation=accepted.build_generation)
    )

    assert scenario.build.status.value == "succeeded"
    assert scenario.build.artifact.digest == IMAGE_DIGEST
    assert scenario.environment.status is EnvironmentInstanceStatus.READY
    assert not scenario.environment.preview_deployment_is_ready
    assert scenario.deployment_scheduled == []
