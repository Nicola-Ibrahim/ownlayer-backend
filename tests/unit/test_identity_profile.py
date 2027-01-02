"""Profile use cases receive identity only from trusted ACTION context."""

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from identity.application.authentication.session_validation import AuthenticatedPrincipal
from identity.application.profile.get_profile import GetProfileHandler, GetProfileQuery
from identity.application.profile.update_profile import UpdateProfileCommand, UpdateProfileHandler
from identity.domain.errors import IdentityValidationError
from identity.domain.user.user import User
from identity.domain.user.username import Username


def test_profile_read_and_update_use_injected_principal():
    user_id = uuid4()
    principal = AuthenticatedPrincipal(user_id, uuid4())

    class Users:
        owner_ids = []

        async def get_profile(self, requested_user_id):
            self.owner_ids.append(requested_user_id)
            return "immutable-name", None

        async def get_for_update(self, requested_user_id):
            self.owner_ids.append(requested_user_id)
            return User.register(requested_user_id, Username("immutable-name"), datetime.now(UTC))

        async def save(self, user):
            self.saved = user

    users = Users()
    profile = asyncio.run(GetProfileHandler(users, principal).execute(GetProfileQuery()))
    updated = asyncio.run(
        UpdateProfileHandler(users, principal).execute(UpdateProfileCommand(display_name="Alice"))
    )
    cleared = asyncio.run(
        UpdateProfileHandler(users, principal).execute(UpdateProfileCommand(display_name=None))
    )

    assert profile.user_id == updated.user_id == user_id
    assert updated.display_name == "Alice"
    assert cleared.display_name is None
    assert users.owner_ids == [user_id, user_id, user_id]


@pytest.mark.parametrize("display_name", ["", "   ", "x" * 101])
def test_profile_validation_rejects_invalid_display_name_before_persistence(display_name):
    class Users:
        async def get_for_update(self, user_id):
            return User.register(user_id, Username("alice"), datetime.now(UTC))

    with pytest.raises(IdentityValidationError):
        asyncio.run(
            UpdateProfileHandler(Users(), AuthenticatedPrincipal(uuid4(), uuid4())).execute(
                UpdateProfileCommand(display_name=display_name)
            )
        )


def test_profile_messages_contain_only_business_input():
    query = GetProfileQuery()
    command = UpdateProfileCommand(display_name=None)
    assert not type(query).model_fields
    assert set(type(command).model_fields) == {"display_name"}
