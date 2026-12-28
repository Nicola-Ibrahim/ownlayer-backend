import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from dishka import Scope

from hub.application.interfaces.infrastructure import (
    CustomerVpsRepository,
    ServerConfigurationRepository,
)
from hub.application.interfaces.onboarding import ProjectOnboardingRepository
from hub.application.interfaces.projects import ProjectRepository
from hub.application.interfaces.services import ServiceRepository
from hub.application.interfaces.source_control import (
    ConnectedRepositoryRepository,
    GitHubAuthorizationAttemptStore,
    GitHubConnectionAttempt,
    SourceControlConnectionRepository,
)
from hub.application.interfaces.source_preparation import SourcePreparationRepository
from hub.application.source_control.connections.complete_github_connection import (
    CompleteGitHubConnectionCommand,
)
from hub.application.source_control.repositories.connect_repository import ConnectRepositoryCommand
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.domain.source_control.repository import ConnectedRepository, RepositorySlug
from hub.infra.authorization import authorize_protected_operation
from hub.infra.hosting.access import ActionHostingAccess
from hub.infra.persistence.authorization_facts import AuthorizationFactsReader
from hub.infra.source_control.authorization_access import ActionGitHubAuthorizationAccess
from hub.infra.source_control.repository_access import ActionGitHubRepositoryAccess
from identity.contracts import (
    AuthenticatedPrincipal,
    IdentityAuthenticationRejected,
    IdentitySessionAuthority,
)
from shared.application.interfaces.unit_of_work import UnitOfWork
from shared.authorization.credentials import RequestCredentials, SessionCredentials
from shared.authorization.interfaces import (
    AuthenticationRequired,
    AuthorizationDecisionPort,
    AuthorizationDenied,
)
from shared.authorization.models import AuthorizationDecision, AuthorizationRequest

NOW = datetime(2026, 12, 27, tzinfo=UTC)


class _FactsReader:
    async def read(self, *, subject_id, operation):
        return AuthorizationRequest(
            subject_id=subject_id,
            action=operation.authorization.action,
            resource_kind=operation.authorization.resource,
        )


class _SessionAuthority:
    def __init__(self) -> None:
        self.revoked = False
        self.calls = 0

    async def authenticate(self, principal, *_args, **_kwargs):
        self.calls += 1
        if self.revoked:
            raise IdentityAuthenticationRejected()
        return principal


class _Authorizer:
    def __init__(self) -> None:
        self.allowed = True
        self.calls = 0

    async def evaluate(self, _request: AuthorizationRequest) -> AuthorizationDecision:
        self.calls += 1
        return AuthorizationDecision(self.allowed, reason=None if self.allowed else "denied")


class _Container:
    def __init__(self) -> None:
        self.authority = _SessionAuthority()
        self.authorizer = _Authorizer()
        self.facts = _FactsReader()
        self.repo_reads = 0
        self.commits = 0
        self.rollbacks = 0
        self.dependencies = {}

    def __call__(self, *, scope, context=None):
        assert scope is Scope.ACTION
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def get(self, dependency):
        if dependency is IdentitySessionAuthority:
            return self.authority
        if dependency is AuthorizationDecisionPort:
            return self.authorizer
        if dependency is AuthorizationFactsReader:
            return self.facts
        if dependency is UnitOfWork:
            container = self

            class ActionUnitOfWork:
                async def run(self, action):
                    connection_before = getattr(
                        getattr(container, "connections", None), "connection", None
                    )
                    attempt_before = getattr(getattr(container, "attempts", None), "attempt", None)
                    try:
                        value = await action()
                    except BaseException:
                        if hasattr(container, "connections"):
                            container.connections.connection = connection_before
                        if hasattr(container, "attempts"):
                            container.attempts.attempt = attempt_before
                        container.rollbacks += 1
                        raise
                    container.commits += 1
                    return value

            return ActionUnitOfWork()
        if dependency is GitHubAuthorizationAttemptStore:
            return self.attempts
        if dependency is SourceControlConnectionRepository:
            return self.connections
        if dependency is ConnectedRepositoryRepository:
            self.repo_reads += 1
            if dependency in self.dependencies:
                return self.dependencies[dependency]
            raise AssertionError("repository persistence must not start after denied authorization")
        if dependency in self.dependencies:
            return self.dependencies[dependency]
        raise AssertionError(f"Unexpected dependency: {dependency}")


def _credentials() -> RequestCredentials:
    return RequestCredentials(
        identity=SessionCredentials("session-token", "csrf-token", csrf_required=True)
    )


def test_opa_revocation_during_provider_call_blocks_the_final_repository_write():
    container = _Container()
    access = ActionGitHubRepositoryAccess(container, _credentials())
    principal = AuthenticatedPrincipal(uuid4(), uuid4())
    command = ConnectRepositoryCommand(
        project_id=uuid4(), connector_id=uuid4(), provider_repository_id="123"
    )

    async def scenario() -> None:
        async with container(scope=Scope.ACTION) as action:
            await authorize_protected_operation(
                action, command, principal=principal, credentials=_credentials()
            )
        # Model OPA revoking the permission while the provider operation is in flight.
        container.authorizer.allowed = False
        candidate = ConnectedRepository(
            id=uuid4(),
            project_id=command.project_id,
            connection_id=command.connector_id,
            provider=SourceControlProvider.GITHUB,
            provider_repository_id="123",
            slug=RepositorySlug("owner/repository"),
            web_url="https://github.com/owner/repository",
            default_branch="main",
        )
        with pytest.raises(AuthorizationDenied):
            await access.associate_repository(
                candidate,
                principal=principal,
                operation=command,
                allow_existing=False,
                conflict_message="already connected",
            )

    asyncio.run(scenario())

    assert container.authorizer.calls == 2
    assert container.rollbacks == 1
    assert container.commits == 0
    assert container.repo_reads == 0


def test_revoked_session_blocks_persistence_before_repository_access():
    container = _Container()
    container.authority.revoked = True
    access = ActionGitHubRepositoryAccess(container, _credentials())
    principal = AuthenticatedPrincipal(uuid4(), uuid4())
    command = ConnectRepositoryCommand(
        project_id=uuid4(), connector_id=uuid4(), provider_repository_id="123"
    )
    candidate = ConnectedRepository(
        id=uuid4(),
        project_id=command.project_id,
        connection_id=command.connector_id,
        provider=SourceControlProvider.GITHUB,
        provider_repository_id="123",
        slug=RepositorySlug("owner/repository"),
        web_url="https://github.com/owner/repository",
        default_branch="main",
    )

    with pytest.raises(AuthenticationRequired):
        asyncio.run(
            access.associate_repository(
                candidate,
                principal=principal,
                operation=command,
                allow_existing=False,
                conflict_message="already connected",
            )
        )

    assert container.rollbacks == 1
    assert container.commits == 0
    assert container.authorizer.calls == 0
    assert container.repo_reads == 0


def test_authorization_attempt_connection_and_completion_share_one_transaction():
    user_id, session_id, project_id = uuid4(), uuid4(), uuid4()
    principal = AuthenticatedPrincipal(user_id, session_id)
    command = CompleteGitHubConnectionCommand(
        project_id=project_id,
        state=f"{project_id}.state",
        code="provider-code",
        verifier="v" * 43,
        now=NOW,
    )
    attempt = GitHubConnectionAttempt(
        state_digest="digest",
        project_id=project_id,
        user_id=user_id,
        session_id=session_id,
        pkce_challenge="challenge",
        status="verifying_user",
        expires_at=NOW + timedelta(minutes=5),
        installation_id=123,
        account_id=456,
        account_login="customer",
    )
    integration = SourceControlConnection(
        id=uuid4(),
        project_id=project_id,
        provider=SourceControlProvider.GITHUB,
        account_login="customer",
        connected_by=user_id,
        installation_id=123,
        account_id=456,
        github_user_id=789,
        github_user_login="octocat",
    )
    container = _Container()
    container.attempts = AttemptStore(attempt)
    container.connections = ConnectionStore(container)
    access = ActionGitHubAuthorizationAccess(container, _credentials())

    async def persist_then_fail() -> None:
        await access.persist_authorized_connection(
            principal,
            command,
            project_id=project_id,
            state=command.state,
            now=NOW,
            integration=integration,
        )

    with pytest.raises(RuntimeError, match="completion write failed"):
        asyncio.run(persist_then_fail())

    assert container.commits == 0
    assert container.rollbacks == 1
    assert container.connections.connection is None
    assert container.attempts.attempt is attempt


class AttemptStore:
    def __init__(self, attempt):
        self.attempt = attempt

    async def get_connection_attempt(self, _digest):
        return self.attempt

    async def complete_connection_attempt(self, _digest):
        self.attempt = None
        raise RuntimeError("completion write failed")


class ConnectionStore:
    def __init__(self, container):
        self.container = container
        self.connection = None

    async def connect_source_control(self, *, integration, now):
        self.connection = integration
        return True


def test_hosting_configuration_reads_share_one_action_transaction():
    container = _Container()
    project_id, service_id, repository_id, preparation_id = (uuid4() for _ in range(4))
    project = object()
    onboarding = type(
        "OnboardingSnapshot",
        (),
        {
            "parameters": type("Parameters", (), {"service_id": service_id})(),
            "source_preparation_id": preparation_id,
        },
    )()
    service = type("ServiceSnapshot", (), {"source_repository_id": repository_id})()
    repository = object()
    preparation = object()

    projects = AsyncMock()
    projects.get.return_value = project
    onboardings = AsyncMock()
    onboardings.get.return_value = onboarding
    services = AsyncMock()
    services.get.return_value = service
    repositories = AsyncMock()
    repositories.get_repository_state.return_value = repository
    preparations = AsyncMock()
    preparations.get.return_value = preparation
    container.dependencies.update(
        {
            ProjectRepository: projects,
            ProjectOnboardingRepository: onboardings,
            ServiceRepository: services,
            ConnectedRepositoryRepository: repositories,
            SourcePreparationRepository: preparations,
        }
    )

    context = asyncio.run(
        ActionHostingAccess(container, RequestCredentials()).get_configuration_context(project_id)
    )

    assert context.project is project
    assert context.onboarding is onboarding
    assert context.service is service
    assert context.repository is repository
    assert context.source_preparation is preparation
    assert container.commits == 1


def test_delivery_configuration_context_groups_related_reads_in_one_action():
    project_id, organization_id = uuid4(), uuid4()
    server_ids = (uuid4(), uuid4())
    project = SimpleNamespace(organization_id=organization_id)
    onboarding = SimpleNamespace(
        parameters=SimpleNamespace(
            development_server_id=server_ids[0],
            production_server_id=server_ids[1],
            service_id=uuid4(),
        ),
        source_preparation_id=None,
    )
    projects, onboardings, services = AsyncMock(), AsyncMock(), AsyncMock()
    projects.get.return_value = project
    onboardings.get.return_value = onboarding
    services.get.return_value = None
    servers, configurations = AsyncMock(), AsyncMock()
    servers.get_for_update.side_effect = lambda *, organization_id, server_id: (
        SimpleNamespace(id=server_id),
        None,
        None,
    )
    servers.get_deployment_credential.return_value = (b"ciphertext", "key-id")
    configurations.get_latest.return_value = object()
    container = _Container()
    container.dependencies.update(
        {
            ProjectRepository: projects,
            ProjectOnboardingRepository: onboardings,
            ServiceRepository: services,
            CustomerVpsRepository: servers,
            ServerConfigurationRepository: configurations,
        }
    )

    context, delivery_servers = asyncio.run(
        ActionHostingAccess(container, RequestCredentials()).get_delivery_configuration_context(
            project_id
        )
    )

    assert context.project is project
    assert context.onboarding is onboarding
    assert tuple(item.server.id for item in delivery_servers if item is not None) == server_ids
    assert servers.get_for_update.await_count == 2
    assert configurations.get_latest.await_count == 2
    assert container.commits == 1
