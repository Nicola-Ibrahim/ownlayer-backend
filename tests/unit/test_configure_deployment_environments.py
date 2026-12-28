import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest

from hub.application.hosting.configure_deployment_environments import (
    ConfigureDeploymentEnvironmentsCommand,
    ConfigureDeploymentEnvironmentsHandler,
)
from hub.application.hosting.disconnect_delivery import (
    DisconnectDeliveryCommand,
    DisconnectDeliveryHandler,
)
from hub.application.interfaces.infrastructure import SshPrivateKey
from hub.application.interfaces.source_control import GitHubInstallation, RepositoryProviderAccess
from hub.application.shared.errors import HubApplicationError
from hub.domain.delivery.specification import (
    ApplicationHealthCheck,
    ApplicationResources,
    DeploymentSpecification,
)
from hub.domain.hosting.blueprint import FASTAPI_VPS_POSTGRESQL, HostingBlueprintParameters
from hub.domain.hosting.onboarding import ProjectOnboarding, ProjectOnboardingStage
from hub.domain.infrastructure.server import (
    DEPLOYMENT_SSH_USERNAME,
    CustomerServerStatus,
    CustomerVps,
    VpsInspection,
)
from hub.domain.infrastructure.server_configuration import ServerConfigurationStatus
from hub.domain.projects.environment import (
    Environment,
    EnvironmentDomain,
    EnvironmentLifetime,
    EnvironmentName,
)
from hub.domain.projects.project import Project, ProjectName
from hub.domain.services.service import Service
from hub.domain.source_control.connection import SourceControlProvider
from hub.domain.source_control.repository import ConnectedRepository, RepositorySlug
from hub.infra.persistence.onboarding_mapping import onboarding_from_row, onboarding_values
from identity.contracts import AuthenticatedPrincipal

NOW = datetime(2026, 12, 14, tzinfo=UTC)
FINGERPRINT = "SHA256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
PRIVATE_KEY = "-----BEGIN OPENSSH PRIVATE KEY-----\ncustomer-private-key\n"


def _verified_server(organization_id, name):
    server_id = uuid4()
    return CustomerVps(
        id=server_id,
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


def _fixture():
    project_id, organization_id, repository_id = uuid4(), uuid4(), uuid4()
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
    parameters = HostingBlueprintParameters(
        service_id=service.id,
        development_environment_id=development.id,
        production_environment_id=production.id,
        development_server_id=development_server.id,
        production_server_id=production_server.id,
        development_domain="dev.example.com",
        production_domain="app.example.com",
        development_host_key_fingerprint=FINGERPRINT,
        production_host_key_fingerprint=FINGERPRINT,
    )
    onboarding = (
        ProjectOnboarding.start(
            onboarding_id=uuid4(), project_id=project_id, organization_id=organization_id
        )
        .select_blueprint(blueprint=FASTAPI_VPS_POSTGRESQL, parameters=parameters)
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
    repository = ConnectedRepository(
        id=repository_id,
        project_id=project_id,
        connection_id=uuid4(),
        provider=SourceControlProvider.GITHUB,
        provider_repository_id="123",
        slug=RepositorySlug("customer/api"),
        web_url="https://github.com/customer/api",
        default_branch="main",
    )
    repository_access = AsyncMock()
    repository_access.get_repository_provider_access.return_value = RepositoryProviderAccess(
        repository.slug.value, GitHubInstallation(installation_id=456)
    )
    hosting = AsyncMock()
    current_onboarding = onboarding
    base_context = SimpleNamespace(
        project=project,
        onboarding=onboarding,
        service=service,
        repository=repository,
        source_preparation=None,
    )
    hosting.get_configuration_context.return_value = base_context

    async def get_context(project_id: UUID):
        return SimpleNamespace(
            project=project if project_id == onboarding.project_id else None,
            onboarding=current_onboarding if project_id == onboarding.project_id else None,
            service=service,
            repository=repository,
            source_preparation=None,
        )

    async def save_onboarding(
        onboarding_state, *, expected_revision, principal, operation, **_expected_context
    ):
        nonlocal current_onboarding
        assert isinstance(principal, AuthenticatedPrincipal)
        assert isinstance(operation, ConfigureDeploymentEnvironmentsCommand)
        if current_onboarding.revision != expected_revision:
            return False
        current_onboarding = onboarding_state
        return True

    hosting.get_configuration_context.side_effect = get_context
    hosting.save_onboarding.side_effect = save_onboarding
    server_by_id = {item.id: item for item in (development_server, production_server)}

    async def get_server_contexts(*, organization_id, server_ids):
        return tuple(
            None
            if server_by_id.get(server_id) is None
            else SimpleNamespace(
                server=server_by_id[server_id],
                deployment_credential=b"deployment-ciphertext",
                deployment_key_id="deploy-key",
                configuration=SimpleNamespace(
                    status=ServerConfigurationStatus.SUCCEEDED,
                    deployment_public_key="ssh-ed25519 YWJj deployment",
                ),
            )
            for server_id in server_ids
        )

    async def get_delivery_context(project_id: UUID):
        context = await get_context(project_id)
        if (
            context.project is None
            or context.onboarding is None
            or context.onboarding.parameters is None
        ):
            return context, ()
        parameters = context.onboarding.parameters
        return context, await get_server_contexts(
            organization_id=context.project.organization_id,
            server_ids=(parameters.development_server_id, parameters.production_server_id),
        )

    hosting.get_delivery_configuration_context.side_effect = get_delivery_context
    cipher = Mock()
    cipher.decrypt.return_value = SshPrivateKey(PRIVATE_KEY)
    github = AsyncMock()
    handler = ConfigureDeploymentEnvironmentsHandler(
        hosting,
        repository_access,
        cipher,
        github,
        AuthenticatedPrincipal(uuid4(), uuid4()),
    )
    command = ConfigureDeploymentEnvironmentsCommand(
        project_id=project_id,
        production_reviewer_ids=(1234,),
    )
    return handler, command, github, repository, (development_server, production_server)


def test_configure_deployment_environments_resolves_scoped_credentials_and_runtime_state():
    handler, command, github, repository, servers = _fixture()

    result = asyncio.run(handler.execute(command))

    assert result.project_id == command.project_id
    assert result.onboarding_revision == 5
    assert result.repository_id == repository.id
    assert result.environments == ("development", "production")
    assert result.secret_names == (
        "DEPLOYMENT_ENDPOINT_URL",
        "DEPLOY_SSH_HOST",
        "DEPLOY_SSH_PORT",
        "DEPLOY_SSH_USER",
        "DEPLOY_SSH_PRIVATE_KEY",
        "DEPLOY_SSH_HOST_KEY_FINGERPRINT",
    )
    assert github.configure_deployment_environment.await_count == 2
    assert handler._hosting.save_onboarding.await_count == 2
    saved_onboarding = handler._hosting.save_onboarding.await_args.args[0]
    assert saved_onboarding.stage.value == "delivery_configured"
    stored_onboarding = onboarding_values(saved_onboarding)
    assert onboarding_from_row(SimpleNamespace(**stored_onboarding)) == saved_onboarding
    production, development = (
        call.args[2] for call in github.configure_deployment_environment.await_args_list
    )
    assert development.name == "development"
    assert development.required_reviewer_ids == ()
    assert production.name == "production"
    assert production.required_reviewer_ids == (1234,)
    for configured_environment, server, domain in zip(
        (development, production), servers, ("dev.example.com", "app.example.com"), strict=True
    ):
        values = {item.name: item.value for item in configured_environment.secrets}
        assert values["DEPLOYMENT_ENDPOINT_URL"] == f"https://{domain}"
        assert values["DEPLOY_SSH_HOST"] == server.hostname
        assert values["DEPLOY_SSH_PORT"] == str(server.port)
        assert values["DEPLOY_SSH_USER"] == DEPLOYMENT_SSH_USERNAME
        assert values["DEPLOY_SSH_USER"] != server.username
        assert values["DEPLOY_SSH_PRIVATE_KEY"] == PRIVATE_KEY
        assert values["DEPLOY_SSH_HOST_KEY_FINGERPRINT"] == FINGERPRINT
    assert PRIVATE_KEY not in repr(development)
    assert PRIVATE_KEY not in repr(production)
    cipher = handler._server_cipher
    assert cipher.decrypt.call_count == 2
    assert all(
        call.kwargs["ciphertext"] == b"deployment-ciphertext"
        and call.kwargs["key_id"] == "deploy-key"
        for call in cipher.decrypt.call_args_list
    )


def test_production_protection_is_configured_before_development_credentials():
    handler, command, github, _repository, _servers = _fixture()
    github.configure_deployment_environment.side_effect = HubApplicationError(
        "deployment_environment_protection_unavailable",
        "Production protection is unavailable",
        kind="conflict",
    )

    with pytest.raises(HubApplicationError, match="Production protection is unavailable"):
        asyncio.run(handler.execute(command))

    assert github.configure_deployment_environment.await_count == 1
    configured_environment = github.configure_deployment_environment.await_args.args[2]
    assert configured_environment.name == "production"


def test_delivery_configuration_persistence_is_idempotent_after_provider_retry():
    handler, command, github, _, servers = _fixture()
    accepted = asyncio.run(
        handler._hosting.get_configuration_context(command.project_id)
    ).onboarding
    configured = accepted.begin_delivery_configuration().complete_delivery_configuration()
    current = configured

    async def get_current(project_id):
        return SimpleNamespace(
            project=handler._hosting.get_configuration_context.return_value.project,
            onboarding=current if project_id == configured.project_id else None,
            service=handler._hosting.get_configuration_context.return_value.service,
            repository=handler._hosting.get_configuration_context.return_value.repository,
            source_preparation=None,
        )

    async def save(update, *, expected_revision, principal, operation, **_expected_context):
        nonlocal current
        if current.revision != expected_revision:
            return False
        current = update
        return True

    handler._hosting.get_configuration_context.side_effect = get_current
    handler._hosting.save_onboarding.side_effect = save

    async def get_delivery_context(project_id):
        context = await get_current(project_id)
        return context, tuple(
            SimpleNamespace(
                server=server,
                deployment_credential=b"deployment-ciphertext",
                deployment_key_id="deploy-key",
                configuration=SimpleNamespace(
                    status=ServerConfigurationStatus.SUCCEEDED,
                    deployment_public_key="ssh-ed25519 YWJj deployment",
                ),
            )
            for server in servers
        )

    handler._hosting.get_delivery_configuration_context.side_effect = get_delivery_context

    result = asyncio.run(handler.execute(command))

    assert result.onboarding_revision == configured.revision + 2
    assert current.stage is ProjectOnboardingStage.DELIVERY_CONFIGURED
    assert current.revision == configured.revision + 2
    assert handler._hosting.save_onboarding.await_count == 2
    assert github.configure_deployment_environment.await_count == 2


def test_disconnect_delivery_revokes_managed_secrets_without_destroying_customer_infrastructure():
    handler, _, _, repository, _ = _fixture()
    fixture_onboarding = asyncio.run(
        handler._hosting.get_configuration_context(
            handler._hosting.get_configuration_context.return_value.project.id
        )
    )
    fixture_context = handler._hosting.get_configuration_context.return_value
    fixture_project = fixture_context.project
    onboarding = fixture_onboarding.onboarding.begin_delivery_configuration()
    onboarding = onboarding.complete_delivery_configuration()
    current = onboarding
    hosting = AsyncMock()
    hosting.get_configuration_context.return_value = SimpleNamespace(
        project=fixture_project,
        onboarding=onboarding,
        service=fixture_context.service,
        repository=repository,
        source_preparation=None,
    )

    async def get_current(project_id):
        return SimpleNamespace(
            project=fixture_project,
            onboarding=current if project_id == onboarding.project_id else None,
            service=fixture_context.service,
            repository=repository,
            source_preparation=None,
        )

    async def save(update, *, expected_revision, principal, operation, **_expected_context):
        nonlocal current
        if current.revision != expected_revision:
            return False
        current = update
        return True

    hosting.get_configuration_context.side_effect = get_current
    hosting.save_onboarding.side_effect = save
    repository_access = AsyncMock()
    repository_access.get_repository_provider_access.return_value = RepositoryProviderAccess(
        repository.slug.value, GitHubInstallation(installation_id=456)
    )
    github = AsyncMock()
    disconnector = DisconnectDeliveryHandler(
        hosting, repository_access, github, AuthenticatedPrincipal(uuid4(), uuid4())
    )
    command = DisconnectDeliveryCommand(project_id=onboarding.project_id)

    result = asyncio.run(disconnector.execute(command))
    assert github.delete_deployment_environment_secret.await_count == 12

    assert result.delivery_connected is False
    assert result.onboarding_revision == current.revision
    assert current.stage is ProjectOnboardingStage.CONFIGURATION_ACCEPTED
    assert len(fixture_project.environments) == 2


def test_deployment_environment_configuration_requires_accepted_customer_configuration():
    handler, command, github, _, _ = _fixture()
    draft = ProjectOnboarding.start(
        onboarding_id=uuid4(), project_id=command.project_id, organization_id=uuid4()
    )
    handler._hosting.get_configuration_context.side_effect = None
    previous_context = handler._hosting.get_configuration_context.return_value
    handler._hosting.get_configuration_context.return_value = SimpleNamespace(
        project=previous_context.project,
        onboarding=draft,
        service=previous_context.service,
        repository=previous_context.repository,
        source_preparation=None,
    )
    handler._hosting.get_delivery_configuration_context.return_value = (
        handler._hosting.get_configuration_context.return_value,
        (),
    )
    handler._hosting.get_delivery_configuration_context.side_effect = None

    with pytest.raises(HubApplicationError, match="Merge and approve"):
        asyncio.run(handler.execute(command))
    github.configure_deployment_environment.assert_not_awaited()


@pytest.mark.parametrize("reviewer_ids", [(), (0,), (-1,), (1, 1), tuple(range(1, 8))])
def test_deployment_environment_command_rejects_invalid_production_reviewers(reviewer_ids):
    with pytest.raises(ValueError):
        ConfigureDeploymentEnvironmentsCommand(
            project_id=uuid4(), production_reviewer_ids=reviewer_ids
        )
