"""OAuth persistence keeps connection creation and attempt completion atomic."""

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import hub.infra.persistence.source_control.connections as persistence_module
from hub.application.interfaces.source_control import GitHubConnectionAttempt
from hub.domain.source_control.connection import SourceControlConnection, SourceControlProvider
from hub.infra.persistence.source_control.connections import (
    SQLAlchemyGitHubAuthorizationPersistence,
)
from identity.application.authentication.session_validation import AuthenticatedPrincipal

NOW = datetime(2026, 12, 27, tzinfo=UTC)


def test_final_oauth_connection_and_attempt_removal_share_one_transaction(monkeypatch):
    user_id, session_id, project_id = uuid4(), uuid4(), uuid4()
    principal = AuthenticatedPrincipal(user_id, session_id)
    state = f"{project_id}.state"
    attempt = GitHubConnectionAttempt(
        state_digest=hashlib.sha256(state.encode()).hexdigest(),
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

    class AttemptStore:
        def __init__(self, _session):
            self.attempt = attempt

        async def get_connection_attempt(self, _digest):
            return self.attempt

        async def complete_connection_attempt(self, _digest):
            self.attempt = None
            raise RuntimeError("completion write failed")

    class ConnectionStore:
        def __init__(self, _session):
            self.connection = None

        async def connect_source_control(self, *, integration, now):
            self.connection = integration
            return True

    class Session:
        def __init__(self):
            self.attempt_store = AttemptStore(self)
            self.connection_store = ConnectionStore(self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        def begin(self):
            session = self

            class Transaction:
                async def __aenter__(self):
                    self.before_attempt = session.attempt_store.attempt
                    self.before_connection = session.connection_store.connection

                async def __aexit__(self, error_type, _error, _traceback):
                    if error_type is not None:
                        session.attempt_store.attempt = self.before_attempt
                        session.connection_store.connection = self.before_connection
                    return False

            return Transaction()

    session = Session()
    monkeypatch.setattr(
        persistence_module, "SQLAlchemyGitHubAuthorizationAttemptStore", AttemptStore
    )
    monkeypatch.setattr(
        persistence_module, "SQLAlchemySourceControlConnectionRepository", ConnectionStore
    )

    class Sessions:
        def __call__(self):
            return session

    persistence = SQLAlchemyGitHubAuthorizationPersistence(Sessions())

    async def persist_then_fail():
        await persistence.persist_authorized_connection(
            principal,
            project_id=project_id,
            state=state,
            now=NOW,
            integration=integration,
        )

    import pytest

    with pytest.raises(RuntimeError, match="completion write failed"):
        asyncio.run(persist_then_fail())

    assert session.connection_store.connection is None
    assert session.attempt_store.attempt is attempt
