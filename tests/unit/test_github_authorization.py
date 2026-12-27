import asyncio
import base64
import hashlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from hub.application.interfaces.source_control import (
    GitHubAuthorizedUser,
    GitHubConnectionAttempt,
    GitHubInstallationAccount,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.connections.complete_github_connection import (
    CompleteGitHubConnectionCommand,
    CompleteGitHubConnectionHandler,
)
from hub.application.source_control.connections.reject_github_connection import (
    RejectGitHubConnectionCommand,
    RejectGitHubConnectionHandler,
)
from hub.application.source_control.connections.start_github_connection import (
    StartGitHubConnectionCommand,
    StartGitHubConnectionHandler,
)
from hub.application.source_control.connections.verify_github_installation import (
    VerifyGitHubInstallationCommand,
    VerifyGitHubInstallationHandler,
)
from identity.contracts import AuthenticatedPrincipal

NOW = datetime(2026, 12, 15, tzinfo=UTC)


def _settings():
    return SimpleNamespace(
        github_app_slug="ownlayer",
        github_client_id="Iv1.test",
        github_client_secret="test-secret",
        github_callback_url="http://localhost:8000/api/v1/source-control/github/complete",
    )


def _attempt(
    project_id, user_id, session_id, state, *, status="install", expires=None, challenge="challenge"
):
    return GitHubConnectionAttempt(
        state_digest=hashlib.sha256(state.encode()).hexdigest(),
        project_id=project_id,
        user_id=user_id,
        session_id=session_id,
        pkce_challenge=challenge,
        status=status,
        expires_at=expires or NOW + timedelta(minutes=10),
        installation_id=123 if status == "authorize" else None,
        account_id=456 if status == "authorize" else None,
        account_login="example-org" if status == "authorize" else None,
    )


def _stored_attempt_repository(attempt):
    repository = AsyncMock()
    stored = [attempt]

    async def get_attempt(_digest):
        return stored[0]

    async def update_attempt(value):
        stored[0] = value

    async def complete_attempt(_digest):
        stored[0] = None

    repository.get_connection_attempt.side_effect = get_attempt
    repository.update_connection_attempt.side_effect = update_attempt
    repository.complete_connection_attempt.side_effect = complete_attempt
    return repository, stored


def test_start_github_connection_binds_state_to_project_user_and_session():
    repository = AsyncMock()
    principal = AuthenticatedPrincipal(uuid4(), uuid4())
    project_id = uuid4()

    result = asyncio.run(
        StartGitHubConnectionHandler(repository, principal, _settings()).execute(
            StartGitHubConnectionCommand(project_id=project_id, now=NOW)
        )
    )

    attempt = repository.add_connection_attempt.await_args.args[0]
    assert attempt.project_id == project_id
    assert attempt.user_id == principal.user_id
    assert attempt.session_id == principal.session_id
    assert attempt.state_digest == hashlib.sha256(result.state.encode()).hexdigest()
    assert attempt.status == "install"
    assert attempt.expires_at == NOW + timedelta(minutes=10)
    assert "github.com/apps/ownlayer/installations/new" in result.authorization_url
    assert result.pkce_verifier.get_secret_value()


def test_installation_verification_advances_attempt_and_returns_oauth_url():
    project_id, user_id, session_id = uuid4(), uuid4(), uuid4()
    state = f"{project_id}.state-token"
    attempt = _attempt(project_id, user_id, session_id, state)
    repository, stored = _stored_attempt_repository(attempt)
    github = AsyncMock()
    account = GitHubInstallationAccount(123, 456, "example-org", False, "Organization")
    github.verify_installation.return_value = account
    handler = VerifyGitHubInstallationHandler(
        repository, github, AuthenticatedPrincipal(user_id, session_id), _settings()
    )
    command = VerifyGitHubInstallationCommand(
        project_id=project_id, state=state, installation_id=123, now=NOW
    )

    deferred = asyncio.run(handler.prepare(command))
    assert stored[0].status == "verifying_installation"
    provider_result = asyncio.run(deferred())
    result = asyncio.run(handler.persist(command, provider_result))

    assert result.is_ok
    assert stored[0].status == "authorize"
    assert stored[0].installation_id == 123
    assert stored[0].account_id == 456
    assert stored[0].account_login == "example-org"
    assert "code_challenge_method=S256" in result.value.authorization_url
    repository.complete_connection_attempt.assert_not_awaited()


def test_installation_callback_cannot_be_replayed_while_verification_is_pending():
    project_id, user_id, session_id = uuid4(), uuid4(), uuid4()
    state = f"{project_id}.state-token"
    repository, stored = _stored_attempt_repository(
        _attempt(project_id, user_id, session_id, state)
    )
    github = AsyncMock()
    handler = VerifyGitHubInstallationHandler(
        repository, github, AuthenticatedPrincipal(user_id, session_id), _settings()
    )
    command = VerifyGitHubInstallationCommand(
        project_id=project_id, state=state, installation_id=123, now=NOW
    )

    asyncio.run(handler.prepare(command))
    with pytest.raises(HubApplicationError) as error:
        asyncio.run(handler.prepare(command))

    assert error.value.code == "github_authorization_state_invalid"
    assert stored[0].status == "verifying_installation"
    github.verify_installation.assert_not_awaited()


def test_github_installation_and_user_authorization_complete_connection():
    project_id, user_id, session_id = uuid4(), uuid4(), uuid4()
    principal = AuthenticatedPrincipal(user_id, session_id)
    repository = AsyncMock()
    stored = [None]

    async def get_attempt(_digest):
        return stored[0]

    async def add_attempt(attempt):
        stored[0] = attempt

    async def update_attempt(attempt):
        stored[0] = attempt

    async def complete_attempt(_digest):
        stored[0] = None

    repository.get_connection_attempt.side_effect = get_attempt
    repository.add_connection_attempt.side_effect = add_attempt
    repository.update_connection_attempt.side_effect = update_attempt
    repository.complete_connection_attempt.side_effect = complete_attempt
    repository.get_connection_by_account.return_value = None
    repository.connect_source_control.return_value = True
    github = AsyncMock()
    github.verify_installation.return_value = GitHubInstallationAccount(
        123, 456, "example-org", False, "Organization"
    )
    github.verify_authorized_installation.return_value = GitHubAuthorizedUser(789, "octocat")
    settings = _settings()
    started = asyncio.run(
        StartGitHubConnectionHandler(repository, principal, settings).execute(
            StartGitHubConnectionCommand(project_id=project_id, now=NOW)
        )
    )

    install = VerifyGitHubInstallationCommand(
        project_id=project_id, state=started.state, installation_id=123, now=NOW
    )
    verify_handler = VerifyGitHubInstallationHandler(repository, github, principal, settings)
    verify_deferred = asyncio.run(verify_handler.prepare(install))
    verify_provider_result = asyncio.run(verify_deferred())
    verify_result = asyncio.run(verify_handler.persist(install, verify_provider_result))
    assert verify_result.value.project_id == project_id

    user_callback = CompleteGitHubConnectionCommand(
        project_id=project_id,
        state=started.state,
        code="single-use-code",
        verifier=started.pkce_verifier.get_secret_value(),
        now=NOW,
    )
    handler = CompleteGitHubConnectionHandler(repository, repository, github, principal)
    provider_result = asyncio.run(asyncio.run(handler.prepare(user_callback))())
    completed = asyncio.run(handler.persist(user_callback, provider_result))

    assert completed.value.connected
    assert stored[0] is None
    connection = repository.connect_source_control.await_args.kwargs["integration"]
    assert connection.account_id == 456
    assert connection.installation_id == 123
    assert connection.github_user_id == 789
    assert connection.github_user_login == "octocat"
    github.verify_authorized_installation.assert_awaited_once_with(
        code="single-use-code",
        verifier=started.pkce_verifier.get_secret_value(),
        installation_id=123,
    )
    repository.complete_connection_attempt.assert_awaited_once()


def test_installation_provider_failure_restores_retryable_install_state():
    project_id, user_id, session_id = uuid4(), uuid4(), uuid4()
    state = f"{project_id}.state-token"
    repository, stored = _stored_attempt_repository(
        _attempt(project_id, user_id, session_id, state)
    )
    github = AsyncMock()
    github.verify_installation.side_effect = HubApplicationError(
        "provider_unavailable", "GitHub is unavailable", kind="unavailable"
    )
    handler = VerifyGitHubInstallationHandler(
        repository, github, AuthenticatedPrincipal(user_id, session_id), _settings()
    )
    command = VerifyGitHubInstallationCommand(
        project_id=project_id, state=state, installation_id=123, now=NOW
    )

    deferred = asyncio.run(handler.prepare(command))
    result = asyncio.run(handler.persist(command, asyncio.run(deferred())))

    assert result.is_fail
    assert stored[0].status == "install"
    repository.complete_connection_attempt.assert_not_awaited()


def test_oauth_provider_failure_consumes_attempt_and_requires_new_flow():
    project_id, user_id, session_id = uuid4(), uuid4(), uuid4()
    state, verifier = f"{project_id}.state-token", "pkce-verifier"
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )
    repository, stored = _stored_attempt_repository(
        _attempt(project_id, user_id, session_id, state, status="authorize", challenge=challenge)
    )
    github = AsyncMock()
    github.verify_authorized_installation.side_effect = HubApplicationError(
        "provider_unavailable", "GitHub is unavailable", kind="unavailable"
    )
    principal = AuthenticatedPrincipal(user_id, session_id)
    handler = CompleteGitHubConnectionHandler(repository, repository, github, principal)
    command = CompleteGitHubConnectionCommand(
        project_id=project_id, state=state, code="single-use", verifier=verifier, now=NOW
    )

    deferred = asyncio.run(handler.prepare(command))
    result = asyncio.run(handler.persist(command, asyncio.run(deferred())))

    assert result.is_fail
    assert stored[0] is None
    repository.complete_connection_attempt.assert_awaited_once()
    with pytest.raises(HubApplicationError):
        asyncio.run(handler.prepare(command))


def test_rejected_authorization_consumes_attempt_without_provider_call():
    project_id, user_id, session_id = uuid4(), uuid4(), uuid4()
    state = f"{project_id}.state-token"
    repository, stored = _stored_attempt_repository(
        _attempt(project_id, user_id, session_id, state)
    )
    handler = RejectGitHubConnectionHandler(repository, AuthenticatedPrincipal(user_id, session_id))

    result = asyncio.run(
        handler.execute(RejectGitHubConnectionCommand(project_id=project_id, state=state, now=NOW))
    )

    assert result.rejected
    assert stored[0] is None
    repository.complete_connection_attempt.assert_awaited_once()


def test_expired_authorization_attempt_is_rejected_before_provider_execution():
    project_id, user_id, session_id = uuid4(), uuid4(), uuid4()
    state = f"{project_id}.expired-state"
    repository = AsyncMock()
    repository.get_connection_attempt.return_value = _attempt(
        project_id,
        user_id,
        session_id,
        state,
        expires=NOW - timedelta(seconds=1),
    )
    github = AsyncMock()
    handler = VerifyGitHubInstallationHandler(
        repository, github, AuthenticatedPrincipal(user_id, session_id), _settings()
    )

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(
            handler.prepare(
                VerifyGitHubInstallationCommand(
                    project_id=project_id, state=state, installation_id=123, now=NOW
                )
            )
        )

    assert error.value.code == "github_authorization_state_invalid"
    github.verify_installation.assert_not_awaited()
