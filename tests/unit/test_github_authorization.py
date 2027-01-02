import asyncio
import base64
import hashlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

import hub.infra.github.authorization as authorization_module
from hub.application.interfaces.source_control import (
    GitHubAuthorizedUser,
    GitHubConnectionAttempt,
    GitHubInstallationAccount,
)
from hub.application.shared.errors import HubApplicationError
from hub.application.source_control.connections.authorization_attempts import (
    invalid_github_state,
    load_github_attempt,
)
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
from hub.infra.github.authorization import GitHubAuthorization
from identity.application.authentication.session_validation import AuthenticatedPrincipal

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


class _AuthorizationPersistence:
    def __init__(self, repository):
        self.repository = repository

    async def load_attempt(self, principal, *, project_id, state, now):
        return await load_github_attempt(
            self.repository, principal, project_id=project_id, state=state, now=now
        )

    async def transition_attempt(
        self, principal, *, project_id, state, now, expected_status, attempt
    ):
        current = await self.load_attempt(principal, project_id=project_id, state=state, now=now)
        if current.status != expected_status:
            raise invalid_github_state()
        await self.repository.update_connection_attempt(attempt)
        return attempt

    async def complete_attempt(self, principal, *, project_id, state, now, state_digest):
        current = await self.load_attempt(principal, project_id=project_id, state=state, now=now)
        if current.state_digest != state_digest:
            raise invalid_github_state()
        await self.repository.complete_connection_attempt(state_digest)

    async def get_connection_by_account(self, **kwargs):
        return await self.repository.get_connection_by_account(**kwargs)

    async def persist_authorized_connection(
        self, principal, *, project_id, state, now, integration
    ):
        attempt = await self.load_attempt(principal, project_id=project_id, state=state, now=now)
        assert attempt.status == "verifying_user"
        connected = await self.repository.connect_source_control(integration=integration, now=now)
        await self.complete_attempt(
            principal,
            project_id=project_id,
            state=state,
            now=now,
            state_digest=attempt.state_digest,
        )
        return connected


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
        _AuthorizationPersistence(repository),
        github,
        AuthenticatedPrincipal(user_id, session_id),
        _settings(),
    )
    command = VerifyGitHubInstallationCommand(
        project_id=project_id, state=state, installation_id=123, now=NOW
    )

    result = asyncio.run(handler.execute(command))
    assert stored[0].status == "authorize"
    assert stored[0].installation_id == 123
    assert stored[0].account_id == 456
    assert stored[0].account_login == "example-org"
    assert "code_challenge_method=S256" in result.authorization_url
    repository.complete_connection_attempt.assert_not_awaited()


def test_installation_callback_cannot_be_replayed_after_advancing_to_authorization():
    project_id, user_id, session_id = uuid4(), uuid4(), uuid4()
    state = f"{project_id}.state-token"
    repository, stored = _stored_attempt_repository(
        _attempt(project_id, user_id, session_id, state)
    )
    github = AsyncMock()
    github.verify_installation.return_value = GitHubInstallationAccount(
        123, 456, "example-org", False, "Organization"
    )
    handler = VerifyGitHubInstallationHandler(
        _AuthorizationPersistence(repository),
        github,
        AuthenticatedPrincipal(user_id, session_id),
        _settings(),
    )
    command = VerifyGitHubInstallationCommand(
        project_id=project_id, state=state, installation_id=123, now=NOW
    )

    asyncio.run(handler.execute(command))
    with pytest.raises(HubApplicationError) as error:
        asyncio.run(handler.execute(command))

    assert error.value.code == "github_authorization_state_invalid"
    assert stored[0].status == "authorize"
    github.verify_installation.assert_awaited_once()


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
    repository.get_connection_by_account.return_value = None
    access = _AuthorizationPersistence(repository)
    verify_handler = VerifyGitHubInstallationHandler(access, github, principal, settings)
    verify_result = asyncio.run(verify_handler.execute(install))
    assert verify_result.project_id == project_id

    user_callback = CompleteGitHubConnectionCommand(
        project_id=project_id,
        state=started.state,
        code="single-use-code",
        verifier=started.pkce_verifier.get_secret_value(),
        now=NOW,
    )
    handler = CompleteGitHubConnectionHandler(access, github, principal)
    completed = asyncio.run(handler.execute(user_callback))

    assert completed.connected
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
        _AuthorizationPersistence(repository),
        github,
        AuthenticatedPrincipal(user_id, session_id),
        _settings(),
    )
    command = VerifyGitHubInstallationCommand(
        project_id=project_id, state=state, installation_id=123, now=NOW
    )

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(handler.execute(command))

    assert failure.value.code == "provider_unavailable"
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
    handler = CompleteGitHubConnectionHandler(
        _AuthorizationPersistence(repository), github, principal
    )
    command = CompleteGitHubConnectionCommand(
        project_id=project_id, state=state, code="single-use", verifier=verifier, now=NOW
    )

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(handler.execute(command))

    assert failure.value.code == "provider_unavailable"
    assert stored[0] is None
    repository.complete_connection_attempt.assert_awaited_once()
    with pytest.raises(HubApplicationError):
        asyncio.run(handler.execute(command))


def test_github_oauth_verification_has_a_total_timeout(monkeypatch):
    monkeypatch.setattr(authorization_module, "_AUTHORIZATION_VERIFICATION_TIMEOUT_SECONDS", 0.001)

    class SlowClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def post(self, *_args, **_kwargs):
            await asyncio.sleep(0.02)

    monkeypatch.setattr(authorization_module.httpx, "AsyncClient", lambda **_kwargs: SlowClient())
    transport = SimpleNamespace(
        oauth_client_id="client-id",
        oauth_client_secret="client-secret",
        oauth_callback_url="https://example.test/callback",
        api_url="https://api.github.com",
    )

    with pytest.raises(HubApplicationError) as failure:
        asyncio.run(
            GitHubAuthorization(transport).verify_authorized_installation(
                code="single-use-code",
                verifier="pkce-verifier",
                installation_id=123,
            )
        )

    assert failure.value.code == "provider_unavailable"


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
        _AuthorizationPersistence(repository),
        github,
        AuthenticatedPrincipal(user_id, session_id),
        _settings(),
    )

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(
            handler.execute(
                VerifyGitHubInstallationCommand(
                    project_id=project_id, state=state, installation_id=123, now=NOW
                )
            )
        )

    assert error.value.code == "github_authorization_state_invalid"
    github.verify_installation.assert_not_awaited()
