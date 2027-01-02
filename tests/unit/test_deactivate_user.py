import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from backend_core.result import Result
from hub.application.projects.account_deactivation import DeactivateAccountMembershipsResult
from hub.application.shared.errors import HubApplicationError
from identity.application.users.deactivate_user import (
    DeactivateUserCommand,
    DeactivateUserHandler,
)
from identity.domain.errors import IdentityValidationError
from identity.domain.user.user import User
from identity.domain.user.username import Username

NOW = datetime(2026, 12, 11, tzinfo=UTC)


def test_deactivation_locks_identity_before_project_policy_and_revokes_related_state() -> None:
    user = User.register(uuid4(), Username("developer"), NOW)
    events: list[str] = []

    class Users:
        async def get_for_update(self, user_id):
            events.append("lock-user")
            assert user_id == user.id
            return user

        async def save(self, changed):
            events.append("save-user")
            assert changed.is_active is False
            assert changed.security_version == user.security_version + 1

        async def invalidate_password_setups(self, user_id, now):
            events.append("invalidate-password-setups")
            assert user_id == user.id
            assert now.tzinfo is UTC

    class Sessions:
        async def revoke_all(self, user_id, now):
            events.append("revoke-sessions")
            assert user_id == user.id
            assert now.tzinfo is UTC
            return 2

    class HubFacadeStub:
        async def execute(self, command):
            events.append("check-project-administrators")
            assert command.user_id == user.id
            events.append("demote-project-administrators")
            return Result.ok(DeactivateAccountMembershipsResult(allowed=True))

    handler = DeactivateUserHandler(Users(), Sessions(), HubFacadeStub())
    result = asyncio.run(handler.execute(DeactivateUserCommand(user_id=user.id)))

    assert result.completed
    assert events == [
        "lock-user",
        "check-project-administrators",
        "demote-project-administrators",
        "save-user",
        "revoke-sessions",
        "invalidate-password-setups",
    ]


def test_denied_project_deactivation_locks_but_does_not_mutate_identity() -> None:
    events: list[str] = []
    user = User.register(uuid4(), Username("developer"), NOW)

    class HubFacadeStub:
        async def execute(self, _command):
            events.append("check-project-administrators")
            return Result.ok(DeactivateAccountMembershipsResult(allowed=False))

    class NoMutation:
        async def get_for_update(self, user_id):
            events.append("lock-user")
            assert user_id == user.id
            return user

        async def save(self, _user):
            raise AssertionError("Denied request must not persist identity changes")

        async def invalidate_password_setups(self, _user_id, _at):
            raise AssertionError("Denied request must not invalidate password setups")

    class NoSessions:
        async def revoke_all(self, _user_id, _at):
            raise AssertionError("Denied request must not revoke sessions")

    handler = DeactivateUserHandler(NoMutation(), NoSessions(), HubFacadeStub())
    with pytest.raises(IdentityValidationError):
        asyncio.run(handler.execute(DeactivateUserCommand(user_id=user.id)))
    assert events == ["lock-user", "check-project-administrators"]


def test_cross_context_failure_propagates_before_identity_mutation() -> None:
    user = User.register(uuid4(), Username("developer"), NOW)
    failure = HubApplicationError(
        "membership_unavailable", "Membership state could not be loaded", kind="unavailable"
    )
    events: list[str] = []

    class HubFacadeStub:
        async def execute(self, _command):
            events.append("check-project-administrators")
            return Result.fail(failure)

    class NoMutation:
        async def get_for_update(self, user_id):
            events.append("lock-user")
            assert user_id == user.id
            return user

        async def save(self, _user):
            raise AssertionError("Cross-context failure must abort before saving the user")

        async def invalidate_password_setups(self, _user_id, _at):
            raise AssertionError("Cross-context failure must preserve password setups")

    class NoSessions:
        async def revoke_all(self, _user_id, _at):
            raise AssertionError("Cross-context failure must preserve sessions")

    handler = DeactivateUserHandler(NoMutation(), NoSessions(), HubFacadeStub())
    with pytest.raises(HubApplicationError) as error:
        asyncio.run(handler.execute(DeactivateUserCommand(user_id=user.id)))

    assert error.value is failure
    assert events == ["lock-user", "check-project-administrators"]
