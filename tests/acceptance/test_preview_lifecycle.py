"""Exercise the complete preview use-case chain with deterministic provider fakes.

This verifies application orchestration and domain transitions. Live GitHub, Docker,
registry, and cloud behavior is covered separately and requires operator infrastructure.
"""

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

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
    ApplicationDeploymentRetryPolicy,
    ApplicationDeploymentStatus,
    ApplicationEndpoint,
)
from hub.domain.delivery.image_build import ImageBuild, ImageBuildRetryPolicy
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
from identity.contracts import AuthenticatedPrincipal
from ownlayer_contracts.delivery import (
    APPLICATION_DEPLOY_TOPIC,
    APPLICATION_DEPLOY_WORKFLOW_TOPIC,
    IMAGE_BUILD_TOPIC,
    IMAGE_BUILD_WORKFLOW_TOPIC,
    application_deploy,
    workflow_application_deploy,
)
from ownlayer_contracts.resources import (
    RESOURCE_OPERATION_TOPIC,
)
from worker.jobs.builds.build_image import BuildImageJob
from worker.jobs.builds.contracts import (
    ImageBuildClaim,
    ImageBuildClaimCandidate,
    ImageBuildExecutionOutput,
    ImageBuildTransitionCandidate,
    PublishedImage,
)
from worker.jobs.deployments.contracts import (
    ApplicationDeploymentClaim,
    ApplicationDeploymentClaimCandidate,
    ApplicationDeploymentTransitionCandidate,
    DeploymentRuntimeEnvironment,
    PreviewApplicationDeploymentScheduled,
)
from worker.jobs.deployments.deploy import DeployApplicationJob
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
            "BACKEND_BUILD_DOCKER_URL",
            Capacity(5, 8000, 8_000_000_000, 20_000_000_000),
        )
        self.runtime_target = InfrastructureTarget(
            "shared",
            "Database and workload target",
            InfrastructureProvider.DOCKER,
            frozenset({TargetCapability.CONTAINER_DEPLOYMENT, TargetCapability.POSTGRES_DATABASE}),
            True,
            "BACKEND_DEPLOYMENT_DOCKER_URL",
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

    async def claim_candidate(self, *, build_id, generation):
        if self.build is None or self.build.id != build_id or self.build.generation != generation:
            return None
        return ImageBuildClaimCandidate(self.build, self.observed_at(), self.environment)

    async def persist_claim(self, *, expected, build, environment):
        self.build = build
        if environment is not None:
            self.environment = environment
        return ImageBuildClaim(build, build.claim_token)

    async def transition_candidate(self, claim):
        if self.build is None or self.build.claim_token != claim.claim_token:
            return None
        return ImageBuildTransitionCandidate(self.build, self.observed_at(), self.environment)

    async def persist_transition(self, *, build, environment=None, **_kwargs):
        self.build = build
        if environment is not None:
            self.environment = environment
        return True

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

    async def claim_deployment_candidate(self, *, deployment_id, generation):
        deployment = self.deployment
        if deployment is None or (deployment.id, deployment.generation) != (
            deployment_id,
            generation,
        ):
            return None
        return ApplicationDeploymentClaimCandidate(deployment, self.observed_at())

    async def persist_deployment_claim(self, *, deployment, **_kwargs):
        self.deployment = deployment
        return ApplicationDeploymentClaim(deployment, deployment.claim_token)

    async def deployment_transition_candidate(self, claim):
        deployment = self.deployment
        if deployment is None or deployment.claim_token != claim.claim_token:
            return None
        return ApplicationDeploymentTransitionCandidate(
            deployment, self.observed_at(), self.environment
        )

    async def persist_deployment_transition(self, *, deployment, environment=None, **_kwargs):
        self.deployment = deployment
        if environment is not None:
            self.environment = environment
        return True

    async def recoverable_deployments(self, limit=100):
        return ()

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


class PreviewExecutionFake:
    def __init__(self, scenario: PreviewScenario) -> None:
        self._scenario = scenario

    async def schedule(self, *, project_id, environment_id, build_id, target):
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
            return None
        now = scenario.observed_at()
        if now >= environment.expires_at:
            return None
        capacity = await scenario.lock_capacity(target_id=target.id, capacity=target.capacity)
        capacity.require_available(environment.deployment_specification.resources)
        deployment = ApplicationDeployment.request(
            deployment_id=uuid4(),
            environment_id=environment.id,
            environment_project_id=environment.project_id,
            build=build,
            target=target,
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
        return PreviewApplicationDeploymentScheduled(
            deployment_id=deployment.id,
            environment_id=environment.id,
            status=deployment.status,
            generation=deployment.generation,
        )

    async def recoverable(self, *, now, limit):
        return ()


class SourceProviderFake:
    async def source_archive(self, build):
        return GitHubSourceArchive(build.source_revision, b"verified source archive")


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
        return ApplicationEndpoint("https://preview.example.test", "opaque-route")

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
    async def resolve(self, *, deployment, environment):
        assert environment is not None
        assert environment.ready_resource_ids == frozenset(environment.resource_ids)
        return DeploymentRuntimeEnvironment(
            (("LOG_LEVEL", "info"), ("DATABASE_URL", "postgresql://user:secret@db.internal/app"))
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


class DeploymentQueueFake:
    def __init__(self, scenario):
        self.scenario = scenario

    async def claim_candidate(self, **kwargs):
        return await self.scenario.claim_deployment_candidate(**kwargs)

    async def persist_claim(self, **kwargs):
        return await self.scenario.persist_deployment_claim(**kwargs)

    async def transition_candidate(self, claim):
        return await self.scenario.deployment_transition_candidate(claim)

    async def persist_transition(self, **kwargs):
        return await self.scenario.persist_deployment_transition(**kwargs)

    async def recoverable_deployments(self, limit=100):
        return await self.scenario.recoverable_deployments(limit)


class AllowDeploymentEffectFake:
    @asynccontextmanager
    async def __call__(self, _deployment_id):
        yield True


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
        ImageBuildRetryPolicy(),
    )
    assert asyncio.run(
        build_worker.execute(build_id=accepted.build_id, generation=accepted.build_generation)
    )
    assert scenario.build.artifact.digest == IMAGE_DIGEST
    assert scenario.environment.build_ready
    assert scenario.environment.preview_deployment_is_ready

    process_preview = DeployPreviewJob(PreviewExecutionFake(scenario), scenario.runtime_target)
    scheduled = asyncio.run(
        process_preview.execute(
            project_id=scenario.project_id,
            environment_id=accepted.environment_id,
            build_id=accepted.build_id,
        )
    )
    assert scheduled is not None
    assert len(scenario.deployment_scheduled) == 1
    scheduled_id, scheduled_generation, _available_at = scenario.deployment_scheduled[0]
    assert (scheduled_id, scheduled_generation) == (scheduled.deployment_id, 1)

    provider = DeploymentProviderFake()
    deployment_worker = DeployApplicationJob(
        DeploymentQueueFake(scenario),
        provider,
        ApplicationDeploymentRetryPolicy(),
        AllowDeploymentEffectFake(),
        RuntimeEnvironmentFake(),
    )
    assert asyncio.run(
        deployment_worker.execute(
            deployment_id=scheduled.deployment_id,
            generation=scheduled.generation,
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
            deployment_id=scheduled.deployment_id,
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
        ImageBuildRetryPolicy(),
    )
    assert asyncio.run(
        worker.execute(build_id=accepted.build_id, generation=accepted.build_generation)
    )

    assert scenario.build.status.value == "succeeded"
    assert scenario.build.artifact.digest == IMAGE_DIGEST
    assert scenario.environment.status is EnvironmentInstanceStatus.READY
    assert not scenario.environment.preview_deployment_is_ready
    assert scenario.deployment_scheduled == []
