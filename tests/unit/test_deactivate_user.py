import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest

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

    class HubAccountDeactivation:
        async def allow_user_deactivation(self, user_id):
            events.append("check-project-administrators")
            assert user_id == user.id
            return True

        async def demote_user_admin_memberships(self, user_id):
            events.append("demote-project-administrators")
            assert user_id == user.id

    handler = DeactivateUserHandler(Users(), Sessions(), HubAccountDeactivation())
    result = asyncio.run(handler.execute(DeactivateUserCommand(user_id=user.id)))

    assert result.completed
    assert events == [
        "lock-user",
        "check-project-administrators",
        "save-user",
        "demote-project-administrators",
        "revoke-sessions",
        "invalidate-password-setups",
    ]


def test_denied_project_deactivation_locks_but_does_not_mutate_identity() -> None:
    events: list[str] = []
    user = User.register(uuid4(), Username("developer"), NOW)

    class HubAccountDeactivation:
        async def allow_user_deactivation(self, _user_id):
            events.append("check-project-administrators")
            return False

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

    handler = DeactivateUserHandler(NoMutation(), NoSessions(), HubAccountDeactivation())
    with pytest.raises(IdentityValidationError):
        asyncio.run(handler.execute(DeactivateUserCommand(user_id=user.id)))
    assert events == ["lock-user", "check-project-administrators"]
