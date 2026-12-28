import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from dishka import Scope

from hub.application.interfaces.source_control import (
    ConnectedRepositoryRepository,
    GitHubAuthorizationAttemptStore,
    GitHubConnectionAttempt,
    SourceControlConnectionRepository,
)
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.infra.persistence.authorization_facts import AuthorizationFactsReader
from hub.infra.source_control.authorization_access import ActionGitHubAuthorizationAccess
from identity.contracts import (
    AuthenticatedPrincipal,
    IdentityAuthenticationRejected,
    IdentitySessionAuthority,
)
from shared.application.interfaces.unit_of_work import UnitOfWork
from shared.authorization.interfaces import (
    AuthorizationDecisionPort,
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


def test_authorization_attempt_connection_and_completion_share_one_transaction():
    user_id, session_id, project_id = uuid4(), uuid4(), uuid4()
    principal = AuthenticatedPrincipal(user_id, session_id)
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
    access = ActionGitHubAuthorizationAccess(container)

    async def persist_then_fail() -> None:
        await access.persist_authorized_connection(
            principal,
            project_id=project_id,
            state=f"{project_id}.state",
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
