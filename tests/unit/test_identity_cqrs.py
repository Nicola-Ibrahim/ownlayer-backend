import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from hub.application.projects.list_project_members import (
    ListProjectMembersHandler,
    ListProjectMembersQuery,
)
from hub.application.projects.manage_project_membership import (
    ManageProjectMembershipCommand,
    ManageProjectMembershipHandler,
)
from hub.domain.errors import InvalidProjectRole
from identity.application.authentication import session_validation
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from identity.application.interfaces.sessions import SessionAuthenticationState
from identity.application.users.create_user import CreateUserCommand, CreateUserHandler
from identity.domain.errors import SessionAuthenticationRejected
from identity.domain.session.expiry import SessionExpiry
from identity.domain.session.session import Session
from identity.domain.user.user import User
from identity.domain.user.username import Username

NOW = datetime(2026, 1, 1, tzinfo=UTC)


class Passwords:
    def hash(self, password: str) -> str:
        return f"encoded:{password}"

    def verify(self, password: str, encoded: str) -> bool:
        return encoded == f"encoded:{password}"


def test_create_internal_user_handler_builds_normalized_domain_name() -> None:
    class ConnectedRepository:
        async def add(self, user, password_hash):
            self.values = (user.username.value, password_hash, user.created_at)
            return uuid4()

    repository = ConnectedRepository()
    asyncio.run(
        CreateUserHandler(repository, Passwords()).execute(
            CreateUserCommand(username=" Developer ", password="long-enough-password")
        )
    )

    assert repository.values[:2] == ("developer", "encoded:long-enough-password")


def test_membership_command_validates_project_role_before_persistence() -> None:
    class ConnectedRepository:
        async def set_membership(self, **values):
            raise AssertionError(f"unexpected persistence call: {values}")

    actor_id, project_id = uuid4(), uuid4()

    with pytest.raises(InvalidProjectRole, match="role"):
        asyncio.run(
            ManageProjectMembershipHandler(
                ConnectedRepository(), AuthenticatedPrincipal(actor_id, uuid4())
            ).execute(
                ManageProjectMembershipCommand(
                    project_id=project_id,
                    user_id=uuid4(),
                    role="owner",
                )
            )
        )


def test_project_member_query_is_read_only_and_project_scoped() -> None:
    project_id = uuid4()

    class ReadRepository:
        async def list_project_members(self, *, project_id, after, limit):
            self.project_id = project_id
            from hub.application.projects.list_project_members import ListProjectMembersResult

            self.after = after
            self.limit = limit
            return ListProjectMembersResult(items=(), has_more=False)

    repository = ReadRepository()
    result = asyncio.run(
        ListProjectMembersHandler(repository).execute(
            ListProjectMembersQuery(
                project_id=project_id,
            )
        )
    )

    assert result.items == ()
    assert repository.project_id == project_id


def test_session_validation_is_internal_and_checks_signed_identity(monkeypatch) -> None:
    user_id, session_id = uuid4(), uuid4()
    user = User.register(user_id, Username("dev"), NOW)
    state = SessionAuthenticationState(
        Session.start(session_id, user, NOW), user, "stored-csrf-digest"
    )

    class ConnectedRepository:
        async def load_authentication_state(self, **values):
            self.values = values
            return state

        async def save(self, _session):
            raise AssertionError("unchanged session should not be saved")

    repository = ConnectedRepository()

    class FixedDateTime:
        @staticmethod
        def now(tz=None):
            assert tz is UTC
            return NOW

    monkeypatch.setattr(session_validation, "datetime", FixedDateTime)
    result = asyncio.run(
        session_validation.authenticate_session(
            repository,
            type("Hasher", (), {"digest": lambda _self, value: f"digest:{value}"})(),
            "private-session",
            user_id,
            session_id,
        )
    )

    assert result == AuthenticatedPrincipal(user_id, session_id)
    assert repository.values == {
        "token_digest": "digest:private-session",
        "session_id": session_id,
        "lock_for_mutation": False,
    }


def test_mutating_session_validation_requires_csrf_before_database_access(monkeypatch) -> None:
    user_id, session_id = uuid4(), uuid4()

    class ConnectedRepository:
        async def load_authentication_state(self, **values):
            self.values = values
            raise AssertionError("missing CSRF must fail before loading session state")

    repository = ConnectedRepository()
    with pytest.raises(SessionAuthenticationRejected):
        asyncio.run(
            session_validation.authenticate_session(
                repository, object(), "private", user_id, session_id, csrf_required=True
            )
        )
    assert not hasattr(repository, "values")


def test_valid_session_needs_no_project_or_membership_facts(monkeypatch) -> None:
    user_id, session_id = uuid4(), uuid4()
    user = User.register(user_id, Username("dev"), NOW)
    state = SessionAuthenticationState(
        Session.start(session_id, user, NOW), user, "stored-csrf-digest"
    )

    class ConnectedRepository:
        async def load_authentication_state(self, **_values):
            return state

    class FixedDateTime:
        @staticmethod
        def now(tz=None):
            assert tz is UTC
            return NOW

    monkeypatch.setattr(session_validation, "datetime", FixedDateTime)
    principal = asyncio.run(
        session_validation.authenticate_session(
            ConnectedRepository(),
            type("Hasher", (), {"digest": lambda _self, value: f"digest:{value}"})(),
            "private-session",
            user_id,
            session_id,
        )
    )
    assert principal.user_id == user_id
    assert principal.session_id == session_id


def test_session_expiring_while_loading_locked_state_is_rejected(monkeypatch) -> None:
    user_id, session_id = uuid4(), uuid4()
    user = User.register(user_id, Username("dev"), NOW)
    session = replace(
        Session.start(session_id, user, NOW),
        expiry=SessionExpiry(NOW.replace(minute=1), NOW.replace(hour=1)),
    )
    state = SessionAuthenticationState(session, user, "stored-csrf-digest")

    class Clock:
        current = NOW

    class FixedDateTime:
        @staticmethod
        def now(tz=None):
            assert tz is UTC
            return Clock.current

    class ConnectedRepository:
        async def load_authentication_state(self, **_values):
            Clock.current = NOW.replace(minute=2)
            return state

    monkeypatch.setattr(session_validation, "datetime", FixedDateTime)
    with pytest.raises(SessionAuthenticationRejected):
        asyncio.run(
            session_validation.authenticate_session(
                ConnectedRepository(),
                type("Hasher", (), {"digest": lambda _self, value: f"digest:{value}"})(),
                "private-session",
                user_id,
                session_id,
            )
        )


def test_mutation_rejects_mismatched_csrf_digest(monkeypatch) -> None:
    user_id, session_id = uuid4(), uuid4()
    user = User.register(user_id, Username("dev"), NOW)
    state = SessionAuthenticationState(
        Session.start(session_id, user, NOW), user, "stored-csrf-digest"
    )

    class ConnectedRepository:
        async def load_authentication_state(self, **_values):
            return state

        async def save(self, _session):
            raise AssertionError("unchanged session should not be saved")

    class FixedDateTime:
        @staticmethod
        def now(tz=None):
            assert tz is UTC
            return NOW

    monkeypatch.setattr(session_validation, "datetime", FixedDateTime)
    hasher = type(
        "Hasher",
        (),
        {
            "digest": lambda _self, value: f"digest:{value}",
            "matches": lambda _self, _value, _expected: False,
        },
    )()
    with pytest.raises(SessionAuthenticationRejected):
        asyncio.run(
            session_validation.authenticate_session(
                ConnectedRepository(),
                hasher,
                "private-session",
                user_id,
                session_id,
                csrf_required=True,
                csrf_token="wrong-token",
            )
        )
