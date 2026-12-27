import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from identity.application.users.accept_beta_invitation import (
    AcceptBetaInvitationCommand,
    AcceptBetaInvitationHandler,
)
from identity.application.users.complete_password_setup import (
    CompletePasswordSetupCommand,
    CompletePasswordSetupHandler,
)
from identity.domain.errors import IdentityValidationError
from identity.domain.user.beta_invitation import BetaInvitation
from identity.domain.user.username import Username


def test_beta_invitation_creates_user_then_consumes_invitation_in_handler_order() -> None:
    events = []
    invitation = BetaInvitation(
        id=uuid4(),
        username=Username("invited-user"),
        token_digest="d" * 64,
        created_at=datetime.now(UTC),
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )

    class Invitations:
        async def get_by_digest_for_update(self, digest):
            events.append(("load", digest))
            return invitation

        async def save(self, accepted):
            events.append(("consume", accepted.accepted_at is not None))

    class Users:
        async def add(self, user, password_hash):
            events.append(("create", user.username.value, password_hash))
            return user.id

    class Passwords:
        def hash(self, password):
            assert password == "Strong-pass-123"
            events.append("hash")
            return "encoded-password"

    class Hasher:
        @staticmethod
        def digest(_secret):
            return "d" * 64

    handler = AcceptBetaInvitationHandler(Invitations(), Users(), Passwords(), Hasher())
    command = AcceptBetaInvitationCommand(
        secret="one-time-secret-which-is-long-enough", password="Strong-pass-123"
    )

    result = asyncio.run(handler.execute(command))

    assert result.username == "invited-user"
    assert events[0] == "hash"
    assert events[1] == ("load", "d" * 64)
    assert events[2] == ("create", "invited-user", "encoded-password")
    assert events[3] == ("consume", True)


def test_missing_password_setup_secret_returns_an_intentional_generic_failure() -> None:
    class Users:
        async def load_password_setup_for_update(self, _digest):
            return None

    class Sessions:
        async def revoke_all(self, *_args):
            raise AssertionError("sessions must not be revoked for an invalid setup")

    class Passwords:
        hashed = False

        def hash(self, password):
            assert password == "Strong-pass-123"
            self.hashed = True
            return "encoded-password"

    class TokenHasher:
        @staticmethod
        def digest(_secret):
            return "digest"

    users = Users()
    passwords = Passwords()
    handler = CompletePasswordSetupHandler(users, Sessions(), passwords, TokenHasher())
    command = CompletePasswordSetupCommand(secret="one-time-secret", new_password="Strong-pass-123")

    with pytest.raises(IdentityValidationError, match="invalid or expired"):
        asyncio.run(handler.execute(command))
    assert passwords.hashed
