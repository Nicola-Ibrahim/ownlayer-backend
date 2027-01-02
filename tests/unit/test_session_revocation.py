"""Session state transitions remain idempotent and handlers use trusted principal facts."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from identity.application.authentication.logout import LogoutCommand, LogoutHandler
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from identity.application.sessions.revoke_all_sessions import (
    RevokeAllSessionsCommand,
    RevokeAllSessionsHandler,
)
from identity.application.sessions.revoke_session import RevokeSessionCommand, RevokeSessionHandler
from identity.domain.session.expiry import SessionExpiry
from identity.domain.session.session import Session


def test_session_revocation_is_idempotent_and_keeps_first_timestamp() -> None:
    created_at = datetime(2026, 1, 1, tzinfo=UTC)
    revoked_at = created_at + timedelta(minutes=1)
    user_id = uuid4()
    session = Session(
        uuid4(), user_id, 1, created_at, created_at, SessionExpiry.from_login(created_at), None
    )
    revoked = session.revoke(revoked_at)
    assert revoked.revoked_at == revoked_at
    assert revoked.revoke(revoked_at + timedelta(minutes=1)) is revoked


def test_session_commands_have_no_actor_or_session_context_fields() -> None:
    assert set(LogoutCommand.model_fields) == set()
    assert set(RevokeAllSessionsCommand.model_fields) == set()
    assert set(RevokeSessionCommand.model_fields) == {"session_id"}


def test_revoke_and_logout_handlers_use_authenticated_principal(monkeypatch) -> None:
    expected_now = datetime(2026, 1, 1, tzinfo=UTC)
    user_id, session_id = uuid4(), uuid4()
    principal = AuthenticatedPrincipal(user_id, session_id)
    session = Session(
        session_id,
        user_id,
        1,
        expected_now,
        expected_now,
        SessionExpiry.from_login(expected_now),
        None,
    )

    class ConnectedRepository:
        async def get_for_update(self, user_id, session_id):
            assert user_id == principal.user_id
            self.target_id = session_id
            return session

        async def save(self, updated):
            self.updated = updated

        async def revoke_all(self, user_id, now):
            assert user_id == principal.user_id
            assert now == expected_now
            return 3

    class FixedDateTime:
        @staticmethod
        def now(tz=None):
            assert tz is UTC
            return expected_now

    monkeypatch.setattr("identity.application.sessions.revoke_session.datetime", FixedDateTime)
    monkeypatch.setattr("identity.application.authentication.logout.datetime", FixedDateTime)
    monkeypatch.setattr("identity.application.sessions.revoke_all_sessions.datetime", FixedDateTime)
    repository = ConnectedRepository()
    asyncio.run(
        RevokeSessionHandler(repository, principal).execute(
            RevokeSessionCommand(session_id=session_id)
        )
    )
    assert repository.target_id == session_id
    assert repository.updated.revoked_at == expected_now
    asyncio.run(LogoutHandler(repository, principal).execute(LogoutCommand()))
    assert repository.target_id == session_id
    assert repository.updated.revoked_at == expected_now
    assert (
        asyncio.run(
            RevokeAllSessionsHandler(repository, principal).execute(RevokeAllSessionsCommand())
        ).revoked
        == 3
    )
