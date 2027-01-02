import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from starlette.requests import Request

from api.core.errors import APIError
from api.identity.authentication.credentials import (
    browser_credentials,
    require_browser_origin,
)
from identity.application.authentication.login import (
    LoginCommand,
    LoginHandler,
    LoginRejectedOutcome,
)
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from identity.application.interfaces.users import LoginAttemptState, UserCredentials
from identity.application.users.change_password import (
    ChangePasswordCommand,
    ChangePasswordHandler,
    ChangePasswordResult,
)
from identity.domain.authentication.login_throttle import LoginThrottle
from identity.domain.errors import IdentityValidationError, SessionAuthenticationRejected
from identity.domain.session.expiry import SessionExpiry
from identity.domain.user.password import NewPassword
from identity.domain.user.user import User
from identity.domain.user.username import Username
from identity.infra.security.opaque_secrets import PepperedTokenHasher
from identity.infra.security.passwords import Argon2idPasswordHasher


def test_browser_mutation_checks_origin_before_locking_and_rejects_invalid_csrf():
    mutation = request(
        headers=(("Origin", "https://other.test"), ("X-CSRF-Token", "csrf")),
        cookies=b"devops_session=session",
        method="POST",
    )
    with pytest.raises(APIError) as origin_denied:
        require_browser_origin(mutation, ("https://hub.test",))
    assert origin_denied.value.status == 401
    valid_request = request(
        headers=(("Origin", "https://hub.test"), ("X-CSRF-Token", "csrf")),
        cookies=b"devops_session=session",
        method="POST",
    )
    credentials = browser_credentials(valid_request)
    assert credentials.session_token == "session"
    assert credentials.csrf_token == "csrf"
    assert credentials.csrf_required


def request(headers=(), cookies=b"", method="GET"):
    raw = [(key.lower().encode(), value.encode()) for key, value in headers]
    if cookies:
        raw.append((b"cookie", cookies))
    return Request({"type": "http", "method": method, "path": "/", "headers": raw})


def test_username_and_password_values_are_normalized_and_bounded():
    assert Username("  Alice.Dev ").value == "alice.dev"
    with pytest.raises(IdentityValidationError):
        Username("not a valid username")
    NewPassword("correct-horse-battery")
    with pytest.raises(IdentityValidationError):
        NewPassword("short")


def test_argon2id_hash_verifies_only_matching_password_and_never_embeds_plaintext():
    hasher = Argon2idPasswordHasher()
    encoded = hasher.hash("correct-horse-battery")
    assert "correct-horse-battery" not in encoded
    assert hasher.verify("correct-horse-battery", encoded)
    assert not hasher.verify("wrong-password", encoded)
    assert not hasher.verify("wrong-password", None)
    assert not hasher.needs_rehash(encoded)


def test_browser_session_expiry_sets_idle_and_absolute_deadlines():
    now = datetime(2026, 11, 1, tzinfo=UTC)
    expiry = SessionExpiry.from_login(now)
    assert expiry.idle_at == now + timedelta(minutes=30)
    assert expiry.absolute_at == now + timedelta(hours=8)


def test_authenticated_principal_contains_only_trusted_identity_identifiers():
    principal = AuthenticatedPrincipal(uuid4(), uuid4())
    assert set(principal.__dataclass_fields__) == {"user_id", "session_id"}


def test_browser_transport_ignores_legacy_project_context_and_rejects_authorization_header():
    parsed = browser_credentials(request(headers=[("X-Project-ID", str(uuid4()))]))
    assert parsed.session_token is None
    with pytest.raises(APIError) as error:
        browser_credentials(
            request(headers=[("Authorization", "Bearer token")], cookies=b"devops_session=session")
        )
    assert error.value.status == 401
    assert error.value.code == "authentication_required"


def test_password_adapter_keeps_legacy_scrypt_verification_and_requests_rehash():
    hasher = Argon2idPasswordHasher()
    salt = bytes(range(16))
    value = __import__("hashlib").scrypt(
        b"legacy-password", salt=salt, n=1 << 14, r=8, p=1, dklen=32
    )
    legacy = f"scrypt${1 << 14}$8$1${salt.hex()}${value.hex()}"
    assert hasher.verify("legacy-password", legacy)
    assert hasher.needs_rehash(legacy)


def test_login_handler_records_rejected_credentials_before_returning_rejection_outcome():
    events = []

    class ConnectedRepository:
        async def get_credentials_by_username(self, username):
            events.append(("find", username.value))
            return None

        async def load_login_attempt_state(self, **values):
            events.append(("lock_login_state", values["username"].value))
            return LoginAttemptState(
                credentials=None,
                throttle=LoginThrottle(values["username_digest"], 0, values["now"]),
            )

        async def save_login_throttle(self, throttle):
            events.append(("save_throttle", throttle.failed_attempts))

    class Tokens:
        def generate(self):
            events.append("csrf-generated")
            return "opaque-secret"

    class SessionTokenIssuer:
        def issue(self, subject, session_id, issued_at, expires_at):
            events.append("jwt-issued")
            return "session-jwt"

    users = ConnectedRepository()
    sessions = ConnectedRepository()
    handler = LoginHandler(
        users,
        sessions,
        Argon2idPasswordHasher(),
        Tokens(),
        PepperedTokenHasher("synthetic-pepper-for-login-tests" * 2),
        SessionTokenIssuer(),
    )

    async def login():
        command = LoginCommand(username=" Alice ", password="wrong")
        return await handler.execute(command)

    assert isinstance(asyncio.run(login()), LoginRejectedOutcome)
    assert events == [
        ("find", "alice"),
        ("lock_login_state", "alice"),
        ("save_throttle", 1),
    ]


def test_password_change_checks_current_password_and_preserves_version_fence():
    hasher = Argon2idPasswordHasher()
    user = User.register(uuid4(), Username("alice"), datetime.now(UTC))
    account = UserCredentials(user, hasher.hash("current-password-value"))
    users = AsyncMock()
    users.get_credentials_by_user_id.return_value = account
    sessions = AsyncMock()
    handler = ChangePasswordHandler(
        users, sessions, hasher, AuthenticatedPrincipal(user.id, uuid4())
    )

    async def check() -> None:
        command = ChangePasswordCommand(
            current_password="current-password-value",
            new_password="new-password-value",
        )
        outcome = await handler.execute(command)
        assert isinstance(outcome, ChangePasswordResult)
        assert users.save_credentials.await_args.kwargs["expected_version"] == 1
        assert users.save_credentials.await_args.kwargs["user"].security_version == 2
        assert hasher.verify(
            "new-password-value", users.save_credentials.await_args.kwargs["password_hash"]
        )
        assert "new-password-value" not in repr(users.save_credentials.await_args.kwargs)
        sessions.revoke_all.assert_awaited_once()
        users.invalidate_password_setups.assert_awaited_once()
        with pytest.raises(SessionAuthenticationRejected):
            await handler.execute(
                ChangePasswordCommand(
                    current_password="incorrect-current-password",
                    new_password="valid-new-password",
                )
            )

    asyncio.run(check())
