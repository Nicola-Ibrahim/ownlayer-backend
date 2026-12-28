import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from hub.application.hosting.configure_deployment_environments import (
    ConfigureDeploymentEnvironmentsCommand,
    ConfigureDeploymentEnvironmentsHandler,
)
from hub.application.hosting.disconnect_delivery import (
    DisconnectDeliveryCommand,
    DisconnectDeliveryHandler,
)
from hub.application.interfaces.infrastructure import ServerConfigurationRepository
from hub.application.interfaces.onboarding import ProjectOnboardingRepository
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.interfaces.projects import ProjectRepository
from hub.application.interfaces.services import ServiceRepository
from hub.application.interfaces.source_control import (
    ConnectedRepositoryStore,
    SourceControlConnectionRepository,
)
from hub.application.messages.hosting import (
    HostingDeliveryConfigurationRequested,
    HostingDeliveryDisconnectionRequested,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DeploymentSpecification,
)
from hub.domain.hosting.blueprint import FASTAPI_VPS_POSTGRESQL, HostingBlueprintParameters
from hub.domain.hosting.onboarding import ProjectOnboarding, ProjectOnboardingStage
from hub.domain.infrastructure.server import CustomerServerStatus, CustomerVps, VpsInspection
from hub.domain.infrastructure.server_configuration import ServerConfigurationStatus
from hub.domain.projects.environment import (
    Environment,
    EnvironmentDomain,
    EnvironmentLifetime,
    EnvironmentName,
)
from hub.domain.projects.project import Project, ProjectName
from hub.domain.services.service import Service
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.domain.source_control.repository import ConnectedRepository, RepositorySlug
from shared.application.interfaces.unit_of_work import UnitOfWork
from worker.jobs.hosting.disconnect_delivery import DisconnectHostingDeliveryJob
from worker.jobs.source_control.contracts import GitHubInstallation as WorkerGitHubInstallation
from worker.providers.github.contracts import GitHubDeploymentProvider

NOW = datetime(2026, 12, 14, tzinfo=UTC)
FINGERPRINT = "SHA256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"


class _ImmediateUnitOfWork:
    async def run(self, action):
        return await action()


class _WorkerContainer:
    def __init__(self, providers):
        self.providers = providers

    def __call__(self, *, scope=None, context=None):
        del scope, context
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def get(self, dependency):
        if dependency is UnitOfWork:
            return _ImmediateUnitOfWork()
        return self.providers[dependency]


def _verified_server(organization_id, name):
    return CustomerVps(
        id=uuid4(),
        organization_id=organization_id,
        name=name,
        hostname=f"{name.casefold()}.example.com",
        port=2222,
        username="developers_hub",
        host_key_fingerprint=FINGERPRINT,
        status=CustomerServerStatus.VERIFIED,
        version=1,
        created_at=NOW,
        verified_at=NOW,
        inspection=VpsInspection(
            address="8.8.8.8",
            operating_system="Linux",
            distribution="ubuntu",
            os_version="24.04",
            architecture="x86_64",
            cpu_count=4,
            memory_bytes=8 * 1024**3,
            available_storage_bytes=100 * 1024**3,
            docker_version="Docker version 27.0",
        ),
    )


def _accepted_onboarding(project_id, organization_id, service_id, development, production):
    return (
        ProjectOnboarding.start(
            onboarding_id=uuid4(), project_id=project_id, organization_id=organization_id
        )
        .select_blueprint(
            blueprint=FASTAPI_VPS_POSTGRESQL,
            parameters=HostingBlueprintParameters(
                service_id=service_id,
                development_environment_id=development.id,
                production_environment_id=production.id,
                development_server_id=development.customer_server_id,
                production_server_id=production.customer_server_id,
                development_domain=development.domain.value,
                production_domain=production.domain.value,
                development_host_key_fingerprint=FINGERPRINT,
                production_host_key_fingerprint=FINGERPRINT,
            ),
        )
        .propose_configuration(
            pull_request_number=1,
            branch="developers-hub/config",
            pull_request_url="https://github.com/customer/api/pull/1",
            head_commit_sha="a" * 40,
        )
        .accept_merged_configuration(
            pull_request_number=1,
            branch="developers-hub/config",
            head_commit_sha="b" * 40,
            merged=True,
            approved_review_count=1,
        )
    )


def _fixture(onboarding=None):
    project_id, organization_id, repository_id, connector_id = (
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
    )
    development_server = _verified_server(organization_id, "development")
    production_server = _verified_server(organization_id, "production")
    development = Environment(
        uuid4(), project_id, EnvironmentName("development"), None, EnvironmentLifetime.PERSISTENT
    ).assign_customer_server(
        server_id=development_server.id, domain=EnvironmentDomain("dev.example.com")
    )
    production = Environment(
        uuid4(), project_id, EnvironmentName("production"), None, EnvironmentLifetime.PERSISTENT
    ).assign_customer_server(
        server_id=production_server.id, domain=EnvironmentDomain("app.example.com")
    )
    project = (
        Project.create(
            project_id=project_id,
            organization_id=organization_id,
            name=ProjectName("customer"),
        )
        .add_environment(development)
        .add_environment(production)
    )
    service = Service(
        id=uuid4(),
        project_id=project_id,
        source_repository_id=repository_id,
        configuration_revision=1,
        specification=DeploymentSpecification(
            service_name="api",
            dockerfile="Dockerfile",
            build_context=".",
            port=8000,
            health_check=ApplicationHealthCheck("/health"),
            resources=ApplicationResources(500, 1024**3),
            dependencies=(),
            environment=(),
            preview_enabled=False,
            preview_lifetime_hours=None,
            target_id="customer-vps",
        ),
    )
    onboarding = onboarding or _accepted_onboarding(
        project_id, organization_id, service.id, development, production
    )
    repository = ConnectedRepository(
        id=repository_id,
        project_id=project_id,
        connection_id=connector_id,
        provider=SourceControlProvider.GITHUB,
        provider_repository_id="123",
        slug=RepositorySlug("customer/api"),
        web_url="https://github.com/customer/api",
        default_branch="main",
    )
    connection = SourceControlConnection(
        connector_id,
        project_id,
        SourceControlProvider.GITHUB,
        "customer",
        uuid4(),
        installation_id=456,
        account_id=789,
        github_user_id=987654,
        github_user_login="octocat",
    )

    onboardings = AsyncMock(spec=ProjectOnboardingRepository)
    onboardings.get_for_update.return_value = onboarding
    onboardings.get.return_value = onboarding
    onboardings.save.return_value = True
    projects = AsyncMock(spec=ProjectRepository)
    projects.get.return_value = project
    services = AsyncMock(spec=ServiceRepository)
    services.get.return_value = service
    repositories = AsyncMock(spec=ConnectedRepositoryStore)
    repositories.get_repository_state.return_value = repository
    connections = AsyncMock(spec=SourceControlConnectionRepository)
    connections.get_source_control_connection.return_value = connection
    servers = AsyncMock()
    servers.get_for_update.side_effect = lambda *, server_id, **_: (
        (development_server if server_id == development_server.id else production_server),
        b"encrypted-key",
        "server-key-v1",
    )
    configurations = AsyncMock(spec=ServerConfigurationRepository)
    configurations.get_latest.return_value = SimpleNamespace(
        status=ServerConfigurationStatus.SUCCEEDED,
        deployment_public_key="ssh-ed25519 YWJj deployment",
    )
    outbox = AsyncMock(spec=TransactionalOutbox)
    configure = ConfigureDeploymentEnvironmentsHandler(
        onboardings,
        projects,
        services,
        repositories,
        connections,
        servers,
        configurations,
        outbox,
    )
    disconnect = DisconnectDeliveryHandler(
        onboardings, projects, services, repositories, connections, outbox
    )
    return SimpleNamespace(
        project=project,
        service=service,
        repository=repository,
        onboarding=onboarding,
        onboardings=onboardings,
        outbox=outbox,
        configure=configure,
        disconnect=disconnect,
        servers=(development_server, production_server),
        project_id=project_id,
    )


def test_delivery_configuration_persists_reviewers_and_schedules_worker():
    fixture = _fixture()
    command = ConfigureDeploymentEnvironmentsCommand(
        project_id=fixture.project_id, production_reviewer_ids=(1234, 5678)
    )

    result = asyncio.run(fixture.configure.execute(command))

    assert result.project_id == fixture.project_id
    assert result.stage is ProjectOnboardingStage.DELIVERY_CONFIGURING
    assert result.onboarding_revision == fixture.onboarding.revision + 1
    saved = fixture.onboardings.save.await_args.args[0]
    assert saved.production_reviewer_ids == (1234, 5678)
    assert saved.stage is ProjectOnboardingStage.DELIVERY_CONFIGURING
    fixture.outbox.schedule.assert_awaited_once_with(
        HostingDeliveryConfigurationRequested(fixture.project_id, saved.revision)
    )
    fixture.servers[0]


def test_duplicate_pending_delivery_configuration_rearms_same_operation():
    fixture = _fixture()
    accepted = fixture.onboarding.begin_delivery_configuration(production_reviewer_ids=(1234,))
    fixture.onboardings.get_for_update.return_value = accepted
    fixture.onboarding = accepted
    command = ConfigureDeploymentEnvironmentsCommand(
        project_id=fixture.project_id, production_reviewer_ids=(1234,)
    )

    result = asyncio.run(fixture.configure.execute(command))

    assert result.stage is ProjectOnboardingStage.DELIVERY_CONFIGURING
    assert result.onboarding_revision == accepted.revision
    fixture.onboardings.save.assert_not_awaited()
    fixture.outbox.schedule.assert_awaited_once_with(
        HostingDeliveryConfigurationRequested(fixture.project_id, accepted.revision)
    )


def test_delivery_configuration_rejects_different_reviewers_for_pending_operation():
    accepted = _fixture().onboarding.begin_delivery_configuration(production_reviewer_ids=(1234,))
    fixture = _fixture(accepted)
    command = ConfigureDeploymentEnvironmentsCommand(
        project_id=fixture.project_id, production_reviewer_ids=(5678,)
    )

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(fixture.configure.execute(command))

    assert failure.value.code == "delivery_configuration_changed"
    fixture.outbox.schedule.assert_not_awaited()


def test_delivery_configuration_requires_accepted_customer_configuration():
    fixture = _fixture(
        ProjectOnboarding.start(onboarding_id=uuid4(), project_id=uuid4(), organization_id=uuid4())
    )
    command = ConfigureDeploymentEnvironmentsCommand(
        project_id=fixture.project_id, production_reviewer_ids=(1234,)
    )

    with pytest.raises(HubApplicationError):
        asyncio.run(fixture.configure.execute(command))
    fixture.outbox.schedule.assert_not_awaited()


def test_delivery_disconnection_stays_pending_until_worker_finishes():
    fixture = _fixture()
    configured = fixture.onboarding.begin_delivery_configuration(
        production_reviewer_ids=(1234,)
    ).complete_delivery_configuration()
    fixture.onboardings.get_for_update.return_value = configured
    fixture.onboarding = configured

    result = asyncio.run(
        fixture.disconnect.execute(DisconnectDeliveryCommand(project_id=fixture.project_id))
    )

    assert result.stage is ProjectOnboardingStage.DELIVERY_DISCONNECTING
    assert result.onboarding_revision == configured.revision + 1
    saved = fixture.onboardings.save.await_args.args[0]
    assert saved.production_reviewer_ids == (1234,)
    fixture.outbox.schedule.assert_awaited_once_with(
        HostingDeliveryDisconnectionRequested(fixture.project_id, saved.revision)
    )


def test_delivery_disconnection_worker_removes_managed_secrets_then_records_success():
    fixture = _fixture()
    disconnecting = (
        fixture.onboarding.begin_delivery_configuration(production_reviewer_ids=(1234,))
        .complete_delivery_configuration()
        .begin_delivery_disconnect()
    )
    fixture.onboardings.get.return_value = disconnecting
    fixture.onboardings.get_for_update.return_value = disconnecting
    github = AsyncMock(spec=GitHubDeploymentProvider)
    connections = AsyncMock(spec=SourceControlConnectionRepository)
    connections.get_source_control_connection.return_value = SourceControlConnection(
        fixture.repository.connection_id,
        fixture.project_id,
        SourceControlProvider.GITHUB,
        "customer",
        uuid4(),
        installation_id=456,
        account_id=789,
        github_user_id=987654,
        github_user_login="octocat",
    )
    container = _WorkerContainer(
        {
            ProjectOnboardingRepository: fixture.onboardings,
            ProjectRepository: AsyncMock(**{"get.return_value": fixture.project}),
            ServiceRepository: AsyncMock(**{"get.return_value": fixture.service}),
            ConnectedRepositoryStore: AsyncMock(
                **{"get_repository_state.return_value": fixture.repository}
            ),
            SourceControlConnectionRepository: connections,
            TransactionalOutbox: fixture.outbox,
        }
    )
    worker = DisconnectHostingDeliveryJob(container, github)

    assert asyncio.run(worker.execute(fixture.project_id, disconnecting.revision))

    assert (
        fixture.onboardings.save.await_args.args[0].stage
        is ProjectOnboardingStage.CONFIGURATION_ACCEPTED
    )
    assert github.delete_deployment_environment_secret.await_count == 12
    assert {
        call.args[2] for call in github.delete_deployment_environment_secret.await_args_list
    } == {"development", "production"}
    assert all(
        call.args[0] == WorkerGitHubInstallation(456) and call.args[1] == "customer/api"
        for call in github.delete_deployment_environment_secret.await_args_list
    )
    assert (
        len({call.args[3] for call in github.delete_deployment_environment_secret.await_args_list})
        == 6
    )


@pytest.mark.parametrize("reviewer_ids", [(), (0,), (-1,), (1, 1), tuple(range(1, 8))])
def test_deployment_environment_command_rejects_invalid_production_reviewers(reviewer_ids):
    with pytest.raises(ValueError):
        ConfigureDeploymentEnvironmentsCommand(
            project_id=uuid4(), production_reviewer_ids=reviewer_ids
        )
