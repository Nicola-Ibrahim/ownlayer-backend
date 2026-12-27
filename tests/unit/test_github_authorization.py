import asyncio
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
from hub.application.source_control.connections.authorization import (
    CompleteGitHubConnectionCommand,
    CompleteGitHubConnectionHandler,
    StartGitHubConnectionCommand,
    StartGitHubConnectionHandler,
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


def test_start_github_connection_binds_state_to_project_user_and_session():
    repository = AsyncMock()
    principal = AuthenticatedPrincipal(uuid4(), uuid4())
    project_id = uuid4()
    handler = StartGitHubConnectionHandler(repository, principal, _settings())

    result = asyncio.run(
        handler.execute(StartGitHubConnectionCommand(project_id=project_id, now=NOW))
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


def test_complete_github_installation_verifies_and_then_persists_stable_account_ids():
    project_id, user_id, session_id = uuid4(), uuid4(), uuid4()
    state = f"{project_id}.state-token"
    attempt = GitHubConnectionAttempt(
        state_digest=hashlib.sha256(state.encode()).hexdigest(),
        project_id=project_id,
        user_id=user_id,
        session_id=session_id,
        pkce_challenge="challenge",
        status="install",
        expires_at=NOW + timedelta(minutes=10),
    )
    repository = AsyncMock()
    stored_attempt = [attempt]

    async def get_attempt(_digest):
        return stored_attempt[0]

    async def update_attempt(updated):
        stored_attempt[0] = updated

    repository.get_connection_attempt.side_effect = get_attempt
    repository.update_connection_attempt.side_effect = update_attempt
    github = AsyncMock()
    account = GitHubInstallationAccount(123, 456, "example-org", False, "Organization")
    github.verify_installation.return_value = account
    handler = CompleteGitHubConnectionHandler(
        repository,
        repository,
        github,
        AuthenticatedPrincipal(user_id, session_id),
        _settings(),
    )
    command = CompleteGitHubConnectionCommand(
        project_id=project_id,
        state=state,
        installation_id=123,
        now=NOW,
    )

    external = asyncio.run(handler.prepare(command))
    provider_result = asyncio.run(external.execute())
    result = asyncio.run(handler.persist(command, provider_result))

    updated_attempt = repository.update_connection_attempt.await_args.args[0]
    assert updated_attempt.status == "authorize"
    assert updated_attempt.installation_id == 123
    assert updated_attempt.account_id == 456
    assert updated_attempt.account_login == "example-org"
    assert "code_challenge_method=S256" in result.authorization_url
    repository.connect_source_control.assert_not_awaited()


def test_installation_callback_cannot_be_replayed_while_verification_is_pending():
    project_id, user_id, session_id = uuid4(), uuid4(), uuid4()
    state = f"{project_id}.state-token"
    attempt = GitHubConnectionAttempt(
        state_digest=hashlib.sha256(state.encode()).hexdigest(),
        project_id=project_id,
        user_id=user_id,
        session_id=session_id,
        pkce_challenge="challenge",
        status="install",
        expires_at=NOW + timedelta(minutes=10),
    )
    repository = AsyncMock()
    stored_attempt = [attempt]

    async def get_attempt(_digest):
        return stored_attempt[0]

    async def update_attempt(updated):
        stored_attempt[0] = updated

    repository.get_connection_attempt.side_effect = get_attempt
    repository.update_connection_attempt.side_effect = update_attempt
    github = AsyncMock()
    handler = CompleteGitHubConnectionHandler(
        repository,
        repository,
        github,
        AuthenticatedPrincipal(user_id, session_id),
        _settings(),
    )
    command = CompleteGitHubConnectionCommand(
        project_id=project_id, state=state, installation_id=123, now=NOW
    )

    asyncio.run(handler.prepare(command))

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(handler.prepare(command))

    assert error.value.code == "github_authorization_state_invalid"
    assert stored_attempt[0].status == "verifying_installation"
    github.verify_installation.assert_not_awaited()


def test_github_app_installation_and_user_authorization_complete_the_connection():
    project_id, user_id, session_id = uuid4(), uuid4(), uuid4()
    principal = AuthenticatedPrincipal(user_id, session_id)
    repository = AsyncMock()
    stored_attempt = [None]

    async def get_attempt(_digest):
        return stored_attempt[0]

    async def add_attempt(attempt):
        stored_attempt[0] = attempt

    async def update_attempt(attempt):
        stored_attempt[0] = attempt

    async def complete_attempt(_digest):
        stored_attempt[0] = None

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
    handler = CompleteGitHubConnectionHandler(repository, repository, github, principal, settings)
    install_callback = CompleteGitHubConnectionCommand(
        project_id=project_id,
        state=started.state,
        installation_id=123,
        now=NOW,
    )
    install_external = asyncio.run(handler.prepare(install_callback))
    install_result = asyncio.run(install_external.execute())
    authorization = asyncio.run(handler.persist(install_callback, install_result))
    assert authorization.authorization_url is not None

    user_callback = CompleteGitHubConnectionCommand(
        project_id=project_id,
        state=started.state,
        code="single-use-code",
        verifier=started.pkce_verifier.get_secret_value(),
        now=NOW,
    )
    user_external = asyncio.run(handler.prepare(user_callback))
    user_result = asyncio.run(user_external.execute())
    completed = asyncio.run(handler.persist(user_callback, user_result))

    assert completed.connected
    assert stored_attempt[0] is None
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


def test_complete_github_connection_rejects_cross_session_callback_before_provider_call():
    project_id, user_id, session_id = uuid4(), uuid4(), uuid4()
    state = f"{project_id}.state-token"
    repository = AsyncMock()
    repository.get_connection_attempt.return_value = GitHubConnectionAttempt(
        state_digest=hashlib.sha256(state.encode()).hexdigest(),
        project_id=project_id,
        user_id=user_id,
        session_id=uuid4(),
        pkce_challenge="challenge",
        status="install",
        expires_at=NOW + timedelta(minutes=10),
    )
    github = AsyncMock()
    handler = CompleteGitHubConnectionHandler(
        repository, repository, github, AuthenticatedPrincipal(user_id, session_id), _settings()
    )
    command = CompleteGitHubConnectionCommand(
        project_id=project_id,
        state=state,
        installation_id=123,
        now=NOW,
    )

    with pytest.raises(HubApplicationError) as error:
        asyncio.run(handler.prepare(command))

    assert error.value.code == "github_authorization_state_invalid"
    github.verify_installation.assert_not_awaited()
