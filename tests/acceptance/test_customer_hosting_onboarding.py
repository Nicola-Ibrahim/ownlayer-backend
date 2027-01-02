"""Exercise durable source inspection through reviewed hosting configuration."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from io import BytesIO
from uuid import UUID, uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from hub.application.delivery.deployments.complete_customer_workflow import (
    CompleteCustomerWorkflowDeploymentCommand,
    CompleteCustomerWorkflowDeploymentHandler,
)
from hub.application.delivery.deployments.promote_application_deployment import (
    PromoteApplicationDeploymentCommand,
    PromoteApplicationDeploymentHandler,
)
from hub.application.delivery.deployments.request_persistent_application_deployment import (
    RequestPersistentApplicationDeploymentCommand,
    RequestPersistentApplicationDeploymentHandler,
)
from hub.application.delivery.image_builds.complete_execution import (
    CompleteImageBuildExecutionCommand,
    CompleteImageBuildExecutionHandler,
)
from hub.application.delivery.image_builds.request_image_build import (
    RequestImageBuildCommand,
    RequestImageBuildHandler,
)
from hub.application.hosting.accept_merged_configuration import (
    AcceptMergedConfigurationCommand,
    AcceptMergedConfigurationHandler,
)
from hub.application.hosting.complete_execution import (
    CompleteHostingConfigurationPublicationCommand,
    CompleteHostingConfigurationPublicationHandler,
    CompleteHostingDeliveryConfigurationCommand,
    CompleteHostingDeliveryConfigurationHandler,
)
from hub.application.hosting.complete_production_deployment import (
    CompleteProductionDeploymentCommand,
    CompleteProductionDeploymentHandler,
)
from hub.application.hosting.configure_deployment_environments import (
    ConfigureDeploymentEnvironmentsCommand,
    ConfigureDeploymentEnvironmentsHandler,
)
from hub.application.hosting.propose_hosting_configuration import (
    ProposeHostingConfigurationCommand,
    ProposeHostingConfigurationHandler,
)
from hub.application.hosting.select_hosting_blueprint import (
    SelectHostingBlueprintCommand,
    SelectHostingBlueprintHandler,
)
from hub.application.infrastructure.servers.request_server_configuration import (
    RequestServerConfigurationCommand,
    RequestServerConfigurationHandler,
)
from hub.application.interfaces.delivery import (
    ApplicationDeploymentRequestAttempt,
    GitHubCommit,
    GitHubPullRequest,
    GitHubPullRequestReviewStatus,
    ImageBuildRequestAttempt,
)
from hub.application.interfaces.infrastructure import SshDeploymentKeyPair, SshPrivateKey
from hub.application.interfaces.source_control import (
    GitHubInstallation,
    RepositoryProviderAccess,
    RepositoryProviderContext,
)
from hub.application.source_control.complete_source_preparation import (
    CompleteSourcePreparationCommand,
    CompleteSourcePreparationHandler,
)
from hub.application.source_control.source.request_source_preparation import (
    RequestSourcePreparationCommand,
    RequestSourcePreparationHandler,
)
from hub.domain.delivery.application_deployment import (
    ApplicationDeploymentStatus,
)
from hub.domain.hosting.blueprint import FASTAPI_VPS_POSTGRESQL_V1_2
from hub.domain.hosting.onboarding import ProjectOnboarding, ProjectOnboardingStage
from hub.domain.infrastructure.server import CustomerServerStatus, CustomerVps, VpsInspection
from hub.domain.infrastructure.server_configuration import (
    ServerConfigurationStatus,
)
from hub.domain.projects.environment import (
    Environment,
    EnvironmentLifetime,
    EnvironmentName,
)
from hub.domain.projects.project import Project, ProjectName
from hub.domain.services.service import Service
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.domain.source_control.repository import ConnectedRepository, RepositorySlug
from hub.domain.source_control.source_preparation import SourcePreparation
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from ownlayer_contracts import (
    ExecutionMessage,
)
from ownlayer_contracts.delivery import (
    CustomerWorkflowDeploymentContext,
    DeploymentEndpointContext,
    ImageBuildExecutionContext,
    ImageBuildExecutionContextRequest,
    ImageBuildExecutionResultMessage,
    ProductionDeploymentCompletedResultMessage,
)
from ownlayer_contracts.hosting import (
    HOSTING_CONFIGURATION_PUBLISH_RESULT_TOPIC,
    HOSTING_DELIVERY_CONFIGURE_RESULT_TOPIC,
    HostingBlueprintParametersContext,
    HostingConfigurationPublicationExecutionContext,
    HostingConfigurationPublicationResultMessage,
    HostingDatabaseDependency,
    HostingDeliveryConfigurationExecutionContext,
    HostingDeliveryEnvironmentContext,
    HostingDeliveryServerContext,
    HostingDeploymentSpecification,
    HostingDisconnectionExecutionContext,
    HostingExecutionContextRequest,
    HostingExecutionResultMessage,
    HostingHealthCheck,
    HostingRuntimeVariable,
    HostingServiceContext,
    configure_hosting_delivery,
    publish_hosting_configuration,
)
from ownlayer_contracts.infrastructure import HostingServerCredentialContext
from ownlayer_contracts.source_control import (
    SourceImportReviewRequest,
    SourceImportReviewResult,
    SourcePreparationExecutionContext,
    SourcePreparationObservation,
    SourcePreparationResultMessage,
)
from worker.jobs.builds.contracts import (
    ExternalImageBuildObservation,
)
from worker.jobs.builds.customer_workflow import CustomerWorkflowImageBuildJob
from worker.jobs.builds.execution_contracts import ImageBuildExecutionLease
from worker.jobs.deployments.contracts import ExternalDeploymentObservation
from worker.jobs.deployments.customer_workflow_execute import ExecuteCustomerDeploymentWorkflowJob
from worker.jobs.deployments.execution_contracts import DeploymentExecutionLease
from worker.jobs.hosting.configure_delivery import ConfigureHostingDeliveryJob
from worker.jobs.hosting.contracts import (
    HostingExecutionContextReader,
)
from worker.jobs.hosting.publish_configuration import PublishHostingConfigurationJob
from worker.jobs.source_control.contracts import ExternalSourceOperationExecution
from worker.jobs.source_control.prepare_source import PrepareSourceJob
from worker.providers.github.archive import ZipSourceArchiveInspector
from worker.providers.github.contracts import GitHubSourceArchive
from worker.providers.hosting.configuration_renderer import FastApiVpsHostingConfigurationRenderer

NOW = datetime.now(UTC)
COMMIT = "a" * 40
MERGED_COMMIT = "b" * 40
HOST_FINGERPRINT = "SHA256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"


class _Outbox:
    def __init__(self):
        self.messages = []

    async def schedule(self, message):
        self.messages.append(message)

    async def enqueue(self, messages):
        self.messages.extend(messages)

    async def rearm(self, messages, *, now=None, cooldown=None):
        del now, cooldown
        self.messages.extend(messages)
        return len(messages)


class HostingScenario:
    """Stateful persistence fakes and controlled GitHub provider for real handlers."""

    def __init__(self) -> None:
        self.project_id, self.organization_id = uuid4(), uuid4()
        self.user_id, self.connector_id, self.repository_id = uuid4(), uuid4(), uuid4()
        self.development_id, self.production_id = uuid4(), uuid4()
        development_server = _verified_server(self.organization_id, "development")
        production_server = _verified_server(self.organization_id, "production")
        self.development_server_id = development_server.id
        self.production_server_id = production_server.id
        self.source_preparation: SourcePreparation | None = None
        self.scheduled_source: tuple | None = None
        self.onboarding = ProjectOnboarding.start(
            onboarding_id=uuid4(),
            project_id=self.project_id,
            organization_id=self.organization_id,
        )
        self.project = Project.create(
            project_id=self.project_id,
            organization_id=self.organization_id,
            name=ProjectName("hosting-acceptance"),
        )
        self.project = self.project.add_environment(
            Environment(
                self.development_id,
                self.project_id,
                EnvironmentName("development"),
                maximum_lifetime_seconds=None,
                lifetime=EnvironmentLifetime.PERSISTENT,
            )
        ).add_environment(
            Environment(
                self.production_id,
                self.project_id,
                EnvironmentName("production"),
                maximum_lifetime_seconds=None,
                lifetime=EnvironmentLifetime.PERSISTENT,
            )
        )
        self.repository = ConnectedRepository(
            id=self.repository_id,
            project_id=self.project_id,
            connection_id=self.connector_id,
            provider=SourceControlProvider.GITHUB,
            provider_repository_id="987654",
            slug=RepositorySlug("customer/hosting-acceptance"),
            web_url="https://github.com/customer/hosting-acceptance",
            default_branch="main",
        )
        self.service = Service(
            id=uuid4(),
            project_id=self.project_id,
            source_repository_id=self.repository_id,
            configuration_revision=1,
            specification=_service_specification(),
        )
        self.servers = {
            self.development_server_id: development_server,
            self.production_server_id: production_server,
        }
        self.pull_request: GitHubPullRequest | None = None
        self.proposed_files = ()
        self.github_environments = []
        self.deployment_credentials = {}
        self.server_configurations = {}
        self.scheduled_server_configurations = []
        self.configured_servers = []
        self.build = None
        self.deployments = {}
        self.active_releases = {}
        self.delivery_time = NOW + timedelta(minutes=6)
        self.scheduled_delivery = None
        self.next_build_observation_at = None
        self.next_deployment_observation_at = None
        self.dispatched_builds = []
        self.dispatched_deployments = []
        self.github = self

    async def resolve_commit(self, _credential, _repository, ref):
        assert ref == "main"
        return GitHubCommit(sha=COMMIT)

    async def get_source_archive(self, _credential, _repository, revision):
        assert revision == COMMIT
        return GitHubSourceArchive(source_revision=revision, content=_source_archive())

    async def create_configuration_pull_request(
        self, _credential, *, repository, default_branch, branch, title, body, files
    ):
        assert repository == "customer/hosting-acceptance"
        assert default_branch == "main"
        assert "Ownlayer" in body
        self.proposed_files = files
        self.pull_request = GitHubPullRequest(
            number=23,
            title=title,
            state="open",
            head_branch=branch,
            head_commit_sha=MERGED_COMMIT,
            web_url="https://github.com/customer/hosting-acceptance/pull/23",
            created_at=NOW,
            updated_at=NOW,
        )
        return self.pull_request

    async def get_pull_request_review_status(self, _credential, _repository, number):
        assert number == 23 and self.pull_request is not None
        return GitHubPullRequestReviewStatus(
            number=number,
            state="closed",
            merged=True,
            base_branch="main",
            head_branch=self.pull_request.head_branch,
            head_commit_sha=MERGED_COMMIT,
            approved_review_count=1,
            web_url=self.pull_request.web_url,
            updated_at=NOW + timedelta(minutes=5),
        )

    async def configure_deployment_environment(self, _credential, _repository, environment):
        self.github_environments.append(environment)


class PreparationStore:
    def __init__(self, scenario: HostingScenario) -> None:
        self.scenario = scenario

    async def current_time(self):
        return NOW

    async def get_active(self, *, project_id, repository_id):
        item = self.scenario.source_preparation
        if (
            item is not None
            and (item.project_id, item.repository_id)
            == (
                project_id,
                repository_id,
            )
            and item.status.value not in {"succeeded", "failed", "cancelled"}
        ):
            return item
        return None

    async def add(self, preparation):
        self.scenario.source_preparation = preparation
        return True

    async def get_for_update(self, *, project_id, preparation_id):
        return await self.get(project_id=project_id, preparation_id=preparation_id)

    async def save(self, preparation, *, expected_version):
        current = self.scenario.source_preparation
        if current is None or current.version != expected_version:
            return False
        self.scenario.source_preparation = preparation
        return True

    async def get(self, *, project_id, preparation_id):
        item = self.scenario.source_preparation
        if item is not None and (item.project_id, item.id) == (project_id, preparation_id):
            return item
        return None


class SourceScheduler:
    def __init__(self, scenario: HostingScenario) -> None:
        self.scenario = scenario

    async def schedule(self, message, *, available_at=None):
        assert isinstance(message, ExecutionMessage)
        self.scenario.scheduled_source = (
            UUID(message.payload["preparation_id"]),
            message.payload["generation"],
            available_at,
        )


class SourceExecutionContext(ExternalSourceOperationExecution):
    def __init__(self, scenario: HostingScenario) -> None:
        self.scenario = scenario

    async def load_creation(self, creation_id):
        del creation_id
        return None

    async def load_import(self, import_id):
        del import_id
        return None

    async def review_import_files(self, request: SourceImportReviewRequest):
        return SourceImportReviewResult(paths=tuple(item.path for item in request.files))

    async def load_preparation(self, *, preparation_id, project_id, generation):
        preparation = self.scenario.source_preparation
        if (
            preparation is None
            or preparation.id != preparation_id
            or preparation.project_id != project_id
            or preparation.generation != generation
            or preparation.status.value != "pending"
        ):
            return None
        return SourcePreparationExecutionContext(
            preparation_id=preparation_id,
            generation=generation,
            project_id=project_id,
            repository_id=preparation.repository_id,
            installation_id=456,
            repository_slug=self.scenario.repository.slug.value,
            requested_ref=preparation.requested_ref,
        )


class OnboardingStore:
    def __init__(self, scenario: HostingScenario) -> None:
        self.scenario = scenario

    async def get(self, *, project_id):
        return self.scenario.onboarding if project_id == self.scenario.project_id else None

    async def get_for_update(self, *, project_id):
        return await self.get(project_id=project_id)

    async def save(self, onboarding, *, expected_revision):
        if self.scenario.onboarding.revision != expected_revision:
            return False
        self.scenario.onboarding = onboarding
        return True


class ProjectStore:
    def __init__(self, scenario: HostingScenario) -> None:
        self.scenario = scenario

    async def get(self, project_id):
        return self.scenario.project if project_id == self.scenario.project_id else None

    async def get_for_update(self, project_id):
        return await self.get(project_id)

    async def save(self, project):
        if project.id != self.scenario.project_id:
            return False
        self.scenario.project = project
        return True


class ServiceStore:
    def __init__(self, scenario: HostingScenario) -> None:
        self.scenario = scenario

    async def get(self, *, project_id, service_id):
        if (project_id, service_id) == (self.scenario.project_id, self.scenario.service.id):
            return self.scenario.service
        return None

    async def get_for_update(self, *, project_id, service_id):
        return await self.get(project_id=project_id, service_id=service_id)

    async def list_active_releases(self, *, project_id, service_ids):
        if project_id != self.scenario.project_id or self.scenario.service.id not in service_ids:
            return ()
        return tuple(self.scenario.active_releases.values())

    async def activate_release(self, release):
        current = self.scenario.active_releases.get(release.environment_id)
        if not release.supersedes(current):
            return False
        self.scenario.active_releases[release.environment_id] = release
        return True


class BuildStore:
    def __init__(self, scenario: HostingScenario) -> None:
        self.scenario = scenario

    async def current_time(self):
        return self.scenario.delivery_time

    async def add(self, build):
        self.scenario.build = build

    async def get(self, *, project_id, repository_id, build_id):
        build = self.scenario.build
        if build is not None and (build.project_id, build.repository_id, build.id) == (
            project_id,
            repository_id,
            build_id,
        ):
            return build
        return None

    async def get_in_project(self, *, project_id, build_id):
        build = self.scenario.build
        if build is not None and (build.project_id, build.id) == (project_id, build_id):
            return build
        return None

    async def get_in_project_for_update(self, *, project_id, build_id):
        return await self.get_in_project(project_id=project_id, build_id=build_id)

    async def save_execution_result(self, build, *, build_log):
        del build_log
        if self.scenario.build is None or self.scenario.build.id != build.id:
            return False
        self.scenario.build = build
        return True

    async def find_idempotent_request(self, *, project_id, requester_id, key):
        return None

    async def add_idempotent_request(self, *, build, requester_id, key):
        self.scenario.build = build
        return ImageBuildRequestAttempt(build, False)


class DeliveryScheduler:
    def __init__(self, scenario: HostingScenario) -> None:
        self.scenario = scenario

    async def schedule(self, message, *, available_at=None):
        self.scenario.scheduled_delivery = (
            UUID(
                message.payload["build_id"]
                if "build_id" in message.payload
                else message.payload["deployment_id"]
            ),
            message.payload["generation"],
            message.topic,
            available_at,
        )


class BuildQueue:
    def __init__(self, scenario: HostingScenario) -> None:
        self.scenario = scenario
        self.attempt = 0
        self.workflow_run_id = None
        self.dispatch_started = False
        self.started_at = scenario.delivery_time
        self.next_attempt: int | None = None

    async def accept(self, context):
        build = self.scenario.build
        return build is not None and (context.build_id, context.generation, context.version) == (
            build.id,
            build.generation,
            build.version,
        )

    async def claim(self, *, build_id, generation, attempt, execution_strategy):
        build = self.scenario.build
        if (
            build is None
            or (build_id, generation) != (build.id, build.generation)
            or execution_strategy != "customer_github_actions"
            or (attempt is not None and attempt != self.attempt + 1)
        ):
            return None
        self.attempt += 1
        return ImageBuildExecutionLease(
            build_id=build_id,
            project_id=build.project_id,
            generation=generation,
            expected_version=build.version,
            attempt=self.attempt,
            execution_strategy=execution_strategy,
            workflow_run_id=self.workflow_run_id,
            workflow_dispatch_started=self.dispatch_started,
            claim_token=uuid4(),
            started_at=self.started_at,
        )

    async def defer_customer_observation(
        self,
        _lease,
        *,
        workflow_run_id,
        dispatch_started,
        available_at,
        cancellation_requested=False,
    ):
        self.workflow_run_id = self.workflow_run_id or workflow_run_id
        self.dispatch_started = self.dispatch_started or dispatch_started
        self.next_attempt = self.attempt + 1
        self.scenario.next_build_observation_at = available_at
        return True

    async def finish(self, lease, *, outcome, **result):
        completed_at = self.scenario.delivery_time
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

        class NoEnvironment:
            async def get_for_build(self, **_kwargs):
                return None

        class NoOutbox:
            async def schedule(self, *_args, **_kwargs):
                return None

        handler = CompleteImageBuildExecutionHandler(
            BuildStore(self.scenario), NoEnvironment(), NoOutbox()
        )
        await handler.execute(CompleteImageBuildExecutionCommand(message=message))
        return True

    async def heartbeat(self, _lease):
        return True

    async def recover_due(self, **_kwargs):
        return 0


class CustomerBuildProviderFake:
    def __init__(self, scenario: HostingScenario) -> None:
        self.scenario = scenario

    async def dispatch(self, build):
        assert build.source_commit_sha == COMMIT
        assert build.service_name == self.scenario.service.specification.service_name
        self.scenario.dispatched_builds.append(build)
        return "501"

    async def observe(self, build):
        assert any(item.id == build.id for item in self.scenario.dispatched_builds)
        assert build.external_workflow_run_id == "501"
        return ExternalImageBuildObservation.from_provider(
            run_id="501",
            status="succeeded",
            image_digest="sha256:" + "c" * 64,
            image_repository="customer/hosting-acceptance",
            observed_at=self.scenario.delivery_time,
        )

    async def cancel(self, _build):
        return True


class DeploymentStore:
    def __init__(self, scenario: HostingScenario) -> None:
        self.scenario = scenario
        self._requests = {}

    async def current_time(self):
        return self.scenario.delivery_time

    async def add(self, deployment):
        self.scenario.deployments[deployment.id] = deployment

    async def find_idempotent_request(self, *, project_id, requester_id, kind, key):
        return self._requests.get((project_id, requester_id, kind, key))

    async def add_idempotent_request(
        self, *, deployment, requester_id, kind, key, request_fingerprint=None
    ):
        scope = (deployment.project_id, requester_id, kind, key)
        existing = self._requests.get(scope)
        if existing is not None:
            return existing
        self.scenario.deployments[deployment.id] = deployment
        created = ApplicationDeploymentRequestAttempt(
            deployment, False, request_fingerprint=request_fingerprint
        )
        self._requests[scope] = ApplicationDeploymentRequestAttempt(
            deployment, True, request_fingerprint=request_fingerprint
        )
        return created

    async def get(self, *, project_id, deployment_id):
        deployment = self.scenario.deployments.get(deployment_id)
        if deployment is not None and deployment.project_id == project_id:
            return deployment
        return None

    async def get_for_execution_context(self, *, deployment_id):
        return self.scenario.deployments.get(deployment_id)

    async def save(self, deployment):
        current = self.scenario.deployments.get(deployment.id)
        if current is None or deployment.version <= current.version:
            return False
        self.scenario.deployments[deployment.id] = deployment
        return True


class WorkflowExecutionRepository:
    def __init__(self) -> None:
        self.lease = None
        self.results = []

    async def claim(self, context):
        if self.lease is not None:
            return None
        self.lease = DeploymentExecutionLease(
            deployment_id=context.deployment_id,
            project_id=context.project_id,
            environment_id=None,
            generation=context.generation,
            expected_version=context.version,
            operation="workflow",
            attempt=max(1, context.attempt + 1),
            claim_token=uuid4(),
            started_at=NOW,
        )
        return self.lease

    async def heartbeat(self, lease):
        return lease == self.lease

    async def finish(self, *args, **kwargs):
        raise AssertionError("Workflow must use its result contract")

    async def finish_customer_workflow(self, lease, result, *, retryable=False):
        assert lease == self.lease
        assert retryable is False
        self.results.append(result)
        self.lease = None
        return True

    async def recover_due(self, *, cooldown_seconds, limit=100):
        del cooldown_seconds, limit
        return 0


class CustomerDeploymentProviderFake:
    def __init__(self, scenario: HostingScenario) -> None:
        self.scenario = scenario

    async def dispatch(self, deployment):
        self.scenario.dispatched_deployments.append(deployment)
        return "701" if deployment.project_environment_id == self.scenario.production_id else "601"

    async def observe(self, deployment):
        environment = next(
            item
            for item in self.scenario.project.environments
            if item.id == deployment.project_environment_id
        )
        number = "701" if environment.name.value == "production" else "601"
        return ExternalDeploymentObservation.from_provider(
            run_id=number,
            status="succeeded",
            endpoint=DeploymentEndpointContext(
                url=f"https://{environment.domain.value}",
                routing_reference=f"vps:{environment.customer_server_id}",
            ),
            observed_at=self.scenario.delivery_time,
        )


class CustomerDeploymentContextReaderFake:
    def __init__(self, scenario: HostingScenario) -> None:
        self.scenario = scenario

    async def get(self, request):
        deployment = self.scenario.deployments[request.deployment_id]
        assert deployment.project_environment_id is not None
        return CustomerWorkflowDeploymentContext(
            deployment_id=deployment.id,
            project_id=deployment.project_id,
            repository_id=deployment.repository_id,
            build_id=deployment.build_id,
            project_environment_id=deployment.project_environment_id,
            generation=deployment.generation,
            version=deployment.version,
            attempt=deployment.attempts,
            status=deployment.status.value,
            source_commit_sha=deployment.artifact.source_revision.commit_sha,
            configuration_digest=deployment.artifact.configuration_digest,
            image_digest=deployment.artifact.digest,
            service_name=deployment.specification.service_name,
            external_workflow_run_id=None,
        )


async def _run_customer_workflow_observation(
    scenario: HostingScenario,
    deployment_id,
    generation: int,
    *,
    provider: CustomerDeploymentProviderFake,
    context_reader: CustomerDeploymentContextReaderFake,
    deployments: DeploymentStore,
    builds: BuildStore,
    services: ServiceStore,
    outbox: _Outbox,
) -> bool:
    scenario.delivery_time = datetime.now(UTC) + timedelta(seconds=1)
    repository = WorkflowExecutionRepository()
    job = ExecuteCustomerDeploymentWorkflowJob(repository, provider, context_reader)
    deployment = scenario.deployments[deployment_id]
    completed = await job.execute(
        deployment_id=deployment_id, generation=generation, version=deployment.version
    )
    if not completed:
        return False
    await CompleteCustomerWorkflowDeploymentHandler(deployments, builds, services).execute(
        CompleteCustomerWorkflowDeploymentCommand(message=repository.results[-1])
    )
    return True


class IntegrationStore:
    def __init__(self, scenario: HostingScenario) -> None:
        self.scenario = scenario

    async def get_repository_state(self, *, project_id, repository_id):
        if (project_id, repository_id) == (
            self.scenario.project_id,
            self.scenario.repository_id,
        ):
            return self.scenario.repository
        return None

    async def get_repository_provider_access(self, *, project_id, repository_id):
        repository = await self.get_repository_state(
            project_id=project_id, repository_id=repository_id
        )
        assert repository is not None
        return RepositoryProviderAccess(
            repository.slug.value, GitHubInstallation(installation_id=456)
        )

    async def get_repository_provider_context(self, *, project_id, repository_id):
        repository = await self.get_repository_state(
            project_id=project_id, repository_id=repository_id
        )
        if repository is None:
            return None
        return RepositoryProviderContext(
            repository_slug=repository.slug.value,
            repository_connected=repository.connected,
            connector_connected=True,
            installation_id=456,
        )

    async def get_source_control_connection(self, *, project_id, connector_id):
        assert (project_id, connector_id) == (
            self.scenario.project_id,
            self.scenario.connector_id,
        )
        return SourceControlConnection(
            self.scenario.connector_id,
            self.scenario.project_id,
            SourceControlProvider.GITHUB,
            "customer",
            self.scenario.user_id,
            installation_id=456,
            account_id=789,
            github_user_id=987654,
            github_user_login="octocat",
        )

    async def get_installation(self, *, project_id, connector_id):
        assert (project_id, connector_id) == (
            self.scenario.project_id,
            self.scenario.connector_id,
        )
        return GitHubInstallation(installation_id=456)


class ServerStore:
    def __init__(self, scenario: HostingScenario) -> None:
        self.scenario = scenario

    async def get_for_update(self, *, organization_id, server_id):
        server = self.scenario.servers.get(server_id)
        if server is None or server.organization_id != organization_id:
            return None
        return server, *self.scenario.deployment_credentials.get(
            server_id, (b"encrypted-fixture", "fixture-key")
        )

    async def current_time(self):
        return NOW

    async def save_deployment_credential(self, server, *, ciphertext, key_id, expected_version):
        current = self.scenario.servers.get(server.id)
        if current is None or current.version != expected_version:
            return False
        self.scenario.servers[server.id] = server
        self.scenario.deployment_credentials[server.id] = (ciphertext, key_id)
        return True

    async def get_deployment_credential(self, *, organization_id, server_id):
        server = self.scenario.servers.get(server_id)
        if server is None or server.organization_id != organization_id:
            return None, None
        return self.scenario.deployment_credentials.get(server_id, (None, None))


class ServerConfigurationStore:
    def __init__(self, scenario: HostingScenario) -> None:
        self.scenario = scenario

    async def add(self, operation):
        self.scenario.server_configurations[operation.server_id] = operation
        return True

    async def get_active(self, *, organization_id, server_id):
        operation = self.scenario.server_configurations.get(server_id)
        if operation is None or operation.organization_id != organization_id:
            return None
        return operation if operation.status is ServerConfigurationStatus.PENDING else None

    async def get_latest(self, *, organization_id, server_id):
        operation = self.scenario.server_configurations.get(server_id)
        if operation is None or operation.organization_id != organization_id:
            return None
        return operation


class HostingExecution(HostingExecutionContextReader):
    """In-memory stand-in for the private Backend execution context boundary."""

    def __init__(self, scenario: HostingScenario) -> None:
        self.scenario = scenario

    async def load_disconnection(self, request: HostingExecutionContextRequest):
        self._require(request, ProjectOnboardingStage.DELIVERY_DISCONNECTING)
        return HostingDisconnectionExecutionContext(
            project_id=request.project_id,
            revision=request.revision,
            repository_slug=self.scenario.repository.slug.value,
            installation_id=456,
        )

    async def load_configuration_publication(self, request: HostingExecutionContextRequest):
        self._require(request, ProjectOnboardingStage.CONFIGURATION_PUBLISHING)
        onboarding = self.scenario.onboarding
        parameters = onboarding.parameters
        preparation = self.scenario.source_preparation
        assert parameters is not None and onboarding.blueprint is not None
        assert preparation is not None and preparation.result is not None
        service = self.scenario.service
        specification = service.specification
        return HostingConfigurationPublicationExecutionContext(
            project_id=request.project_id,
            revision=request.revision,
            blueprint_id=onboarding.blueprint.id,
            blueprint_version=onboarding.blueprint.version,
            parameters=HostingBlueprintParametersContext(
                service_id=parameters.service_id,
                development_environment_id=parameters.development_environment_id,
                production_environment_id=parameters.production_environment_id,
                development_server_id=parameters.development_server_id,
                production_server_id=parameters.production_server_id,
                development_domain=parameters.development_domain,
                production_domain=parameters.production_domain,
                development_host_key_fingerprint=parameters.development_host_key_fingerprint,
                production_host_key_fingerprint=parameters.production_host_key_fingerprint,
                service_configuration_revision=service.configuration_revision,
            ),
            service=HostingServiceContext(
                service_id=service.id,
                source_repository_id=service.source_repository_id,
                configuration_revision=service.configuration_revision,
                specification=HostingDeploymentSpecification(
                    service_name=specification.service_name,
                    dockerfile=specification.dockerfile,
                    build_context=specification.build_context,
                    port=specification.port,
                    health_check=HostingHealthCheck(
                        path=specification.health_check.path,
                        timeout_seconds=specification.health_check.timeout_seconds,
                    ),
                    dependencies=tuple(
                        HostingDatabaseDependency(kind=item.kind, version=item.version)
                        for item in specification.dependencies
                    ),
                    environment=tuple(
                        HostingRuntimeVariable(
                            name=item.name,
                            public_value=item.public_value,
                            secret_configured=item.secret_reference is not None,
                        )
                        for item in specification.environment
                    ),
                ),
            ),
            repository_slug=self.scenario.repository.slug.value,
            default_branch=self.scenario.repository.default_branch,
            installation_id=456,
            source_commit_sha=onboarding.source_commit_sha,
            source_inspection=_source_observation(preparation.result),
        )

    async def load_delivery_configuration(self, request: HostingExecutionContextRequest):
        self._require(request, ProjectOnboardingStage.DELIVERY_CONFIGURING)
        onboarding = self.scenario.onboarding
        parameters = onboarding.parameters
        assert parameters is not None
        environments = {item.id: item for item in self.scenario.project.environments}
        delivery_environments = []
        server_contexts = []
        for name, environment_id, server_id in (
            (
                "development",
                parameters.development_environment_id,
                parameters.development_server_id,
            ),
            (
                "production",
                parameters.production_environment_id,
                parameters.production_server_id,
            ),
        ):
            environment = environments[environment_id]
            delivery_environments.append(
                HostingDeliveryEnvironmentContext(
                    environment_id=environment.id,
                    server_id=server_id,
                    name=name,
                    domain=environment.domain.value,
                    required_reviewer_ids=(
                        onboarding.production_reviewer_ids if name == "production" else ()
                    ),
                    ssh_username="developers-hub-deploy",
                )
            )
            server = self.scenario.servers[server_id]
            configuration = self.scenario.server_configurations.get(server_id)
            server_contexts.append(
                HostingDeliveryServerContext(
                    server_id=server_id,
                    server_version=server.version,
                    verified=server.status is CustomerServerStatus.VERIFIED,
                    configuration_succeeded=(
                        configuration is not None
                        and configuration.status is ServerConfigurationStatus.SUCCEEDED
                    ),
                )
            )
        return HostingDeliveryConfigurationExecutionContext(
            project_id=request.project_id,
            revision=request.revision,
            repository_slug=self.scenario.repository.slug.value,
            installation_id=456,
            environments=(delivery_environments[0], delivery_environments[1]),
            servers=(server_contexts[0], server_contexts[1]),
        )

    def _require(self, request, stage):
        if (
            request.project_id != self.scenario.project_id
            or request.revision != self.scenario.onboarding.revision
            or self.scenario.onboarding.stage is not stage
        ):
            raise AssertionError("Worker requested context for a stale onboarding revision")


def _source_observation(inspection):
    return SourcePreparationObservation(
        commit_sha=inspection.source_revision.commit_sha,
        archive_sha256=inspection.archive_sha256,
        expanded_size_bytes=inspection.expanded_size_bytes,
        application_type=inspection.application_type,
        detected_frameworks=inspection.detected_frameworks,
        dockerfile_paths=inspection.dockerfile_paths,
        dependency_manifest_paths=inspection.dependency_manifest_paths,
        ci_workflow_paths=inspection.ci_workflow_paths,
        deployment_configuration_paths=inspection.deployment_configuration_paths,
        warnings=inspection.warnings,
        path_lists_truncated=inspection.path_lists_truncated,
        manifest_scan_limited=inspection.manifest_scan_limited,
        application_module=inspection.application_module,
        dependency_manifest_path=inspection.dependency_manifest_path,
    )


async def _apply_hosting_result(scenario: HostingScenario, execution_message: ExecutionMessage):
    repository = OnboardingStore(scenario)
    if execution_message.topic == HOSTING_CONFIGURATION_PUBLISH_RESULT_TOPIC:
        handler = CompleteHostingConfigurationPublicationHandler(repository)
        await handler.execute(
            CompleteHostingConfigurationPublicationCommand(
                message=HostingConfigurationPublicationResultMessage.model_validate_json(
                    json.dumps(execution_message.payload)
                )
            )
        )
    elif execution_message.topic == HOSTING_DELIVERY_CONFIGURE_RESULT_TOPIC:
        handler = CompleteHostingDeliveryConfigurationHandler(repository)
        await handler.execute(
            CompleteHostingDeliveryConfigurationCommand(
                message=HostingExecutionResultMessage.model_validate_json(
                    json.dumps(execution_message.payload)
                )
            )
        )
    else:
        raise AssertionError(f"Unexpected hosting result topic: {execution_message.topic}")


class ServerConfigurationScheduler:
    def __init__(self, scenario: HostingScenario) -> None:
        self.scenario = scenario

    async def schedule(self, message, *, available_at=None):
        assert isinstance(message, ExecutionMessage)
        self.scenario.scheduled_server_configurations.append(
            (UUID(message.payload["operation_id"]), available_at)
        )


class DeploymentCredentialCipher:
    key_id = "acceptance-key"

    def encrypt(self, *, server_id, organization_id, private_key):
        assert server_id and organization_id
        assert private_key.value.startswith("-----BEGIN OPENSSH PRIVATE KEY-----")
        return b"encrypted-deployment-key"

    def decrypt(self, *, server_id, organization_id, ciphertext, key_id):
        assert server_id and organization_id
        assert ciphertext == b"encrypted-deployment-key"
        assert key_id == self.key_id
        return SshPrivateKey("-----BEGIN OPENSSH PRIVATE KEY-----\nfixture-key\n")


class DeploymentCredentialContextReader:
    def __init__(self, scenario):
        self.scenario = scenario

    async def get(self, request):
        server = self.scenario.servers[request.server_id]
        assert request.project_id == self.scenario.project_id
        assert request.onboarding_revision == self.scenario.onboarding.revision
        assert request.expected_server_version == server.version
        return HostingServerCredentialContext(
            project_id=request.project_id,
            onboarding_revision=request.onboarding_revision,
            server_id=server.id,
            expected_server_version=server.version,
            hostname=server.hostname,
            port=server.port,
            username=server.username,
            host_key_fingerprint=server.host_key_fingerprint,
            private_key="-----BEGIN OPENSSH PRIVATE KEY-----\nfixture-key\n",
        )


class DeploymentKeyGenerator:
    def generate(self):
        return SshDeploymentKeyPair(
            private_key=SshPrivateKey("-----BEGIN OPENSSH PRIVATE KEY-----\nfixture-key\n"),
            public_key="ssh-ed25519 YWNjZXB0YW5jZQ== acceptance-key",
        )


class CustomerRuntimeProviderFake:
    def __init__(self, scenario: HostingScenario) -> None:
        self.scenario = scenario

    async def configure(self, server, *, deployment_public_key):
        assert server.status is CustomerServerStatus.VERIFIED
        assert deployment_public_key.startswith("ssh-ed25519 ")
        self.scenario.configured_servers.append(server.id)


def test_source_revision_flows_through_reviewed_fastapi_hosting_configuration():
    scenario = HostingScenario()

    async def run():
        request = RequestSourcePreparationHandler(
            PreparationStore(scenario), IntegrationStore(scenario), SourceScheduler(scenario)
        )
        preparation = await request.execute(
            RequestSourcePreparationCommand(
                project_id=scenario.project_id,
                repository_id=scenario.repository_id,
                ref="main",
            )
        )
        assert preparation.status.value == "pending"
        assert scenario.scheduled_source == (
            preparation.preparation_id,
            preparation.generation,
            preparation.created_at,
        )

        outbox = _Outbox()
        worker = PrepareSourceJob(
            SourceExecutionContext(scenario),
            scenario.github,
            ZipSourceArchiveInspector(),
            outbox,
        )
        processed = await worker.execute(
            preparation_id=preparation.preparation_id,
            generation=preparation.generation,
            project_id=scenario.project_id,
        )
        assert processed
        result_message = SourcePreparationResultMessage.model_validate_json(
            json.dumps(outbox.messages[-1].payload)
        )
        await CompleteSourcePreparationHandler(PreparationStore(scenario), _Outbox()).execute(
            CompleteSourcePreparationCommand(message=result_message)
        )
        inspected = scenario.source_preparation
        assert inspected is not None and inspected.result is not None
        assert inspected.result.source_revision.commit_sha == COMMIT
        assert inspected.result.application_type == "fastapi"
        assert inspected.result.application_module == "main:app"
        assert inspected.result.dependency_manifest_path == "requirements.txt"

        selection = SelectHostingBlueprintHandler(
            OnboardingStore(scenario),
            ProjectStore(scenario),
            ServiceStore(scenario),
            IntegrationStore(scenario),
            ServerStore(scenario),
            PreparationStore(scenario),
        )
        selected = await selection.execute(
            SelectHostingBlueprintCommand(
                project_id=scenario.project_id,
                blueprint_id=FASTAPI_VPS_POSTGRESQL_V1_2.id,
                blueprint_version=FASTAPI_VPS_POSTGRESQL_V1_2.version,
                service_id=scenario.service.id,
                source_preparation_id=inspected.id,
                development_environment_id=scenario.development_id,
                production_environment_id=scenario.production_id,
                development_server_id=scenario.development_server_id,
                production_server_id=scenario.production_server_id,
                development_domain="dev.example.com",
                production_domain="app.example.com",
            )
        )
        assert selected.source_commit_sha == COMMIT
        assert scenario.onboarding.stage is ProjectOnboardingStage.BLUEPRINT_SELECTED

        onboarding_store = OnboardingStore(scenario)
        project_store = ProjectStore(scenario)
        service_store = ServiceStore(scenario)
        integration_store = IntegrationStore(scenario)
        preparation_store = PreparationStore(scenario)
        outbox = _Outbox()
        proposal_handler = ProposeHostingConfigurationHandler(
            onboarding_store,
            project_store,
            service_store,
            integration_store,
            preparation_store,
            outbox,
        )
        proposal_command = ProposeHostingConfigurationCommand(project_id=scenario.project_id)
        proposed = await proposal_handler.execute(proposal_command)
        assert proposed.stage is ProjectOnboardingStage.CONFIGURATION_PUBLISHING
        assert proposed.pull_request_number is None
        assert outbox.messages == [
            publish_hosting_configuration(scenario.project_id, proposed.revision)
        ]
        hosting_execution = HostingExecution(scenario)
        publication_worker = PublishHostingConfigurationJob(
            hosting_execution,
            scenario.github,
            FastApiVpsHostingConfigurationRenderer(),
            outbox,
        )
        assert await publication_worker.execute(scenario.project_id, proposed.revision)
        await _apply_hosting_result(scenario, outbox.messages[-1])
        assert scenario.onboarding.stage is ProjectOnboardingStage.CONFIGURATION_PROPOSED
        assert scenario.onboarding.configuration_pull_request_number == 23
        assert scenario.onboarding.configuration_pull_request_url == (
            "https://github.com/customer/hosting-acceptance/pull/23"
        )
        assert scenario.onboarding.configuration_head_commit_sha == MERGED_COMMIT
        proposed_files = {
            item.path: item.content.decode("utf-8") for item in scenario.proposed_files
        }
        assert "Dockerfile" in proposed_files
        assert ".github/workflows/developers-hub-build.yml" in proposed_files
        assert proposed_files[".github/workflows/developers-hub-build.yml"].startswith(
            "name: Ownlayer build"
        )
        assert "replace-with-a-random-secret" in proposed_files["deployment/.env.example"]
        assert "fixture-only-github-token" not in "\n".join(proposed_files.values())

        integration_store = IntegrationStore(scenario)
        accept = AcceptMergedConfigurationHandler(
            OnboardingStore(scenario),
            ServiceStore(scenario),
            integration_store,
            integration_store,
            scenario.github,
        )
        accept_command = AcceptMergedConfigurationCommand(project_id=scenario.project_id)
        accepted = await accept.execute(accept_command)
        assert accepted.stage is ProjectOnboardingStage.CONFIGURATION_ACCEPTED
        assert accepted.accepted_head_commit_sha == MERGED_COMMIT
        assert scenario.onboarding.source_preparation_id == inspected.id
        assert scenario.onboarding.source_commit_sha == COMMIT

        servers = ServerStore(scenario)
        configurations = ServerConfigurationStore(scenario)
        runtime_provider = CustomerRuntimeProviderFake(scenario)
        for server_id in (scenario.development_server_id, scenario.production_server_id):
            configure_server = RequestServerConfigurationHandler(
                servers,
                configurations,
                ServerConfigurationScheduler(scenario),
                DeploymentCredentialCipher(),
                DeploymentKeyGenerator(),
            )
            scheduled = await configure_server.execute(
                RequestServerConfigurationCommand(
                    organization_id=scenario.organization_id,
                    server_id=server_id,
                )
            )
            assert scheduled.status is ServerConfigurationStatus.PENDING
            operation = scenario.server_configurations[server_id]
            await runtime_provider.configure(
                scenario.servers[server_id], deployment_public_key=operation.deployment_public_key
            )
            scenario.server_configurations[server_id] = operation.apply_worker_result(
                generation=operation.dispatch_generation,
                expected_server_version=operation.expected_server_version,
                attempt=1,
                outcome="succeeded",
                error_code=None,
                now=operation.created_at + timedelta(seconds=1),
            )
        assert scenario.configured_servers == [
            scenario.development_server_id,
            scenario.production_server_id,
        ]
        assert len(scenario.scheduled_server_configurations) == 2

        delivery_outbox = _Outbox()
        configure_delivery = ConfigureDeploymentEnvironmentsHandler(
            onboarding_store,
            project_store,
            service_store,
            integration_store,
            integration_store,
            ServerStore(scenario),
            ServerConfigurationStore(scenario),
            delivery_outbox,
        )
        delivery_command = ConfigureDeploymentEnvironmentsCommand(
            project_id=scenario.project_id,
            production_reviewer_ids=(1234,),
        )
        configured_delivery = await configure_delivery.execute(delivery_command)
        assert configured_delivery.stage is ProjectOnboardingStage.DELIVERY_CONFIGURING
        assert scenario.onboarding.production_reviewer_ids == (1234,)
        assert delivery_outbox.messages == [
            configure_hosting_delivery(scenario.project_id, configured_delivery.onboarding_revision)
        ]
        delivery_worker = ConfigureHostingDeliveryJob(
            hosting_execution,
            scenario.github,
            DeploymentCredentialContextReader(scenario),
            delivery_outbox,
        )
        assert await delivery_worker.execute(
            scenario.project_id, configured_delivery.onboarding_revision
        )
        await _apply_hosting_result(scenario, delivery_outbox.messages[-1])
        assert scenario.onboarding.stage is ProjectOnboardingStage.DELIVERY_CONFIGURED
        configured_environments = {item.name: item for item in scenario.github_environments}
        assert configured_environments["development"].required_reviewer_ids == ()
        assert configured_environments["production"].required_reviewer_ids == (1234,)

        builds = BuildStore(scenario)
        scheduler = DeliveryScheduler(scenario)
        request_build = RequestImageBuildHandler(
            builds,
            IntegrationStore(scenario),
            ServiceStore(scenario),
            scheduler,
            catalog=None,
            build_target_id="unused-for-customer-workflows",
            principal=AuthenticatedPrincipal(scenario.user_id, uuid4()),
        )
        build_result = await request_build.execute(
            RequestImageBuildCommand(
                project_id=scenario.project_id,
                repository_id=scenario.repository_id,
                service_id=scenario.service.id,
                source_commit_sha=COMMIT,
                idempotency_key="customer-hosting-build",
            )
        )
        assert build_result.source_commit_sha == COMMIT
        assert scenario.scheduled_delivery[0] == build_result.build_id

        class ScenarioBuildContextReader:
            def __init__(self, value: HostingScenario) -> None:
                self._scenario = value

            async def load(
                self, request: ImageBuildExecutionContextRequest
            ) -> ImageBuildExecutionContext:
                current = self._scenario.build
                assert current is not None
                assert (request.build_id, request.generation) == (
                    current.id,
                    current.generation,
                )
                return ImageBuildExecutionContext(
                    build_id=current.id,
                    project_id=current.project_id,
                    repository_id=current.repository_id,
                    generation=current.generation,
                    version=current.version,
                    attempt=current.attempts,
                    source_commit_sha=current.source_revision.commit_sha,
                    configuration_digest=current.configuration_digest,
                    architecture=current.architecture,
                    dockerfile_path=current.dockerfile_path,
                    build_context=current.build_context,
                    target_id=current.target_id,
                    execution_strategy=current.execution_strategy.value,
                    service_id=current.service_id,
                    service_configuration_revision=current.service_configuration_revision,
                    service_name=(
                        None
                        if current.service_configuration is None
                        else current.service_configuration.service_name
                    ),
                    started_at=current.started_at,
                    completed_at=current.completed_at,
                )

        build_queue = BuildQueue(scenario)
        build_worker = CustomerWorkflowImageBuildJob(
            build_queue,
            CustomerBuildProviderFake(scenario),
            ScenarioBuildContextReader(scenario),
        )
        assert await build_worker.execute(
            build_id=build_result.build_id, generation=build_result.generation
        )
        scenario.delivery_time += timedelta(minutes=1)
        assert build_queue.next_attempt == 2
        assert await build_worker.execute(
            build_id=build_result.build_id,
            generation=build_result.generation,
            attempt=build_queue.next_attempt,
        )
        build = scenario.build
        assert build is not None and build.deployable_artifact is not None
        assert build.source_revision.commit_sha == inspected.result.source_revision.commit_sha

        deployments = DeploymentStore(scenario)
        deployment_request = RequestPersistentApplicationDeploymentHandler(
            ProjectStore(scenario),
            builds,
            deployments,
            scheduler,
            OnboardingStore(scenario),
            AuthenticatedPrincipal(scenario.user_id, uuid4()),
        )
        scenario.delivery_time = datetime.now(UTC) - timedelta(seconds=1)
        development_request = await deployment_request.execute(
            RequestPersistentApplicationDeploymentCommand(
                project_id=scenario.project_id,
                build_id=build.id,
                environment_id=scenario.development_id,
                idempotency_key="hosting-persistent-1",
            )
        )
        provider = CustomerDeploymentProviderFake(scenario)
        context_reader = CustomerDeploymentContextReaderFake(scenario)
        assert await _run_customer_workflow_observation(
            scenario,
            development_request.deployment_id,
            development_request.generation,
            provider=provider,
            context_reader=context_reader,
            deployments=deployments,
            builds=builds,
            services=ServiceStore(scenario),
            outbox=scheduler,
        )
        scenario.delivery_time += timedelta(minutes=1)
        assert await _run_customer_workflow_observation(
            scenario,
            development_request.deployment_id,
            development_request.generation,
            provider=provider,
            context_reader=context_reader,
            deployments=deployments,
            builds=builds,
            services=ServiceStore(scenario),
            outbox=scheduler,
        )
        development_deployment = scenario.deployments[development_request.deployment_id]
        assert development_deployment.status is ApplicationDeploymentStatus.READY
        assert development_deployment.artifact == build.deployable_artifact

        promote = PromoteApplicationDeploymentHandler(
            ProjectStore(scenario),
            builds,
            deployments,
            scheduler,
            OnboardingStore(scenario),
            AuthenticatedPrincipal(scenario.user_id, uuid4()),
        )
        scenario.delivery_time = datetime.now(UTC) - timedelta(seconds=1)
        production_request = await promote.execute(
            PromoteApplicationDeploymentCommand(
                project_id=scenario.project_id,
                deployment_id=development_deployment.id,
                production_environment_id=scenario.production_id,
                idempotency_key="hosting-promotion-1",
            )
        )
        assert production_request.build_id == build.id
        assert production_request.environment_id == scenario.production_id
        scenario.delivery_time += timedelta(minutes=1)
        assert await _run_customer_workflow_observation(
            scenario,
            production_request.deployment_id,
            production_request.generation,
            provider=provider,
            context_reader=context_reader,
            deployments=deployments,
            builds=builds,
            services=ServiceStore(scenario),
            outbox=scheduler,
        )
        scenario.delivery_time += timedelta(minutes=1)
        assert await _run_customer_workflow_observation(
            scenario,
            production_request.deployment_id,
            production_request.generation,
            provider=provider,
            context_reader=context_reader,
            deployments=deployments,
            builds=builds,
            services=ServiceStore(scenario),
            outbox=scheduler,
        )
        production_deployment = scenario.deployments[production_request.deployment_id]
        assert production_deployment.status is ApplicationDeploymentStatus.READY
        assert production_deployment.artifact == development_deployment.artifact
        assert scenario.active_releases[scenario.production_id].deployment_id == (
            production_deployment.id
        )
        await CompleteProductionDeploymentHandler(OnboardingStore(scenario)).execute(
            CompleteProductionDeploymentCommand(
                message=ProductionDeploymentCompletedResultMessage(
                    project_id=scenario.project_id,
                    deployment_id=production_deployment.id,
                    environment_id=scenario.production_id,
                    generation=production_deployment.generation,
                    completed_at=production_deployment.ready_at,
                )
            )
        )
        assert scenario.onboarding.completed_at == production_deployment.ready_at

    asyncio.run(run())


def _source_archive() -> bytes:
    archive = BytesIO()
    with ZipFile(archive, "w", compression=ZIP_DEFLATED) as source:
        source.writestr(
            "repository/main.py",
            "from fastapi import FastAPI\napp = FastAPI()\n",
        )
        source.writestr("repository/requirements.txt", "fastapi==0.115.0\n")
    return archive.getvalue()


def _service_specification():
    from hub.domain.delivery.specification import (
        ApplicationHealthCheck,
        ApplicationResources,
        DeploymentSpecification,
    )

    return DeploymentSpecification(
        service_name="api",
        dockerfile="Dockerfile",
        build_context=".",
        port=8000,
        health_check=ApplicationHealthCheck("/health"),
        resources=ApplicationResources(cpu_millis=500, memory_bytes=512 * 1024**2),
        dependencies=(),
        environment=(),
        preview_enabled=False,
        preview_lifetime_hours=None,
        target_id="local",
    )


def _verified_server(organization_id, name):
    server = CustomerVps.register(
        server_id=uuid4(),
        organization_id=organization_id,
        name=name,
        hostname=f"{name}.example.com",
        port=22,
        username="devops",
        host_key_fingerprint=HOST_FINGERPRINT,
        now=NOW,
    )
    inspection = VpsInspection(
        address="8.8.8.8",
        operating_system="Linux",
        distribution="ubuntu",
        os_version="24.04",
        architecture="x86_64",
        cpu_count=4,
        memory_bytes=8 * 1024**3,
        available_storage_bytes=100 * 1024**3,
        docker_version="27.0",
    )
    verified = server.confirm_verification(inspection=inspection, now=NOW)
    assert verified.status is CustomerServerStatus.VERIFIED
    return verified
