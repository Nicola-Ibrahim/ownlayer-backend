"""Application workflow for establishing a password-authenticated session."""

import asyncio
from datetime import UTC, datetime
from typing import ClassVar
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from identity.application.interfaces.security import PasswordHasher, TokenGenerator, TokenHasher
from identity.application.interfaces.session_tokens import SessionTokenIssuer
from identity.application.interfaces.sessions import SessionRepository
from identity.application.interfaces.users import UserCredentials, UserRepository
from identity.contracts import AuthenticatedPrincipal
from identity.domain.authentication.login_throttle import LoginThrottlePolicy
from identity.domain.errors import SessionAuthenticationRejected
from identity.domain.session.session import Session
from identity.domain.user.username import Username
from shared.mediator import AuthorizationMetadata, Command, command_handler
from shared.mediator.staged import DeferredExecution
from shared.result import Result


class LoginResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    session_token: str = Field(repr=False)
    csrf_token: str = Field(repr=False)
    principal: AuthenticatedPrincipal
    absolute_expires_at: datetime


class LoginCommand(BaseModel, Command[LoginResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(mode="public")

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=1024, repr=False)


@command_handler(LoginCommand, staged=True, persists_result=True)
class LoginHandler:
    def __init__(
        self,
        users: UserRepository,
        sessions: SessionRepository,
        passwords: PasswordHasher,
        tokens: TokenGenerator,
        hasher: TokenHasher,
        session_token_issuer: SessionTokenIssuer,
    ) -> None:
        self.users = users
        self.sessions = sessions
        self.passwords = passwords
        self.tokens = tokens
        self.hasher = hasher
        self.session_token_issuer = session_token_issuer
        self.throttle_policy = LoginThrottlePolicy()

    async def prepare(
        self, command: LoginCommand
    ) -> DeferredExecution[tuple[UserCredentials | None, bool, str | None]]:
        username = Username(command.username)
        credentials = await self.get_credentials(username)
        passwords = self.passwords
        password = command.password

        async def verify() -> tuple[UserCredentials | None, bool, str | None]:
            password_matches = await asyncio.to_thread(
                passwords.verify,
                password,
                credentials.password_hash if credentials is not None else None,
            )
            accepted = (
                credentials.user.accepts_credentials(password_matches=password_matches)
                if credentials is not None
                else False
            )
            replacement_hash = None
            if (
                credentials is not None
                and accepted
                and passwords.needs_rehash(credentials.password_hash)
            ):
                replacement_hash = await asyncio.to_thread(passwords.hash, password)
            return credentials, accepted, replacement_hash

        return verify

    async def get_credentials(self, username: Username) -> UserCredentials | None:
        """Load the first-phase snapshot; callers close that transaction before verification."""
        return await self.users.get_credentials_by_username(username)

    async def persist(
        self,
        command: LoginCommand,
        attempt: tuple[UserCredentials | None, bool, str | None],
    ) -> Result[LoginResult]:
        credentials, accepted, replacement_hash = attempt
        outcome = await self.persist_attempt(
            Username(command.username), credentials, accepted, replacement_hash
        )
        if outcome is None:
            return Result.fail(SessionAuthenticationRejected())
        return Result.ok(outcome)

    async def persist_attempt(
        self,
        username: Username,
        credentials: UserCredentials | None,
        accepted: bool,
        replacement_hash: str | None,
    ) -> LoginResult | None:
        """Revalidate and persist the attempt, throttle, password rehash, and session atomically."""
        now = datetime.now(UTC)
        state = await self.users.load_login_attempt_state(
            username=username,
            username_digest=self.hasher.digest(username.value),
            now=now,
        )
        if state.throttle.is_locked(now):
            return None

        current = state.credentials
        credential_snapshot_matches = (
            credentials is not None
            and current is not None
            and current.user.id == credentials.user.id
            and current.user.security_version == credentials.user.security_version
        )
        if not accepted or not credential_snapshot_matches or current is None:
            await self.users.save_login_throttle(
                state.throttle.record_failure(now, self.throttle_policy)
            )
            return None

        await self.users.save_login_throttle(state.throttle.reset(now))
        user = current.user
        if replacement_hash is not None:
            hash_saved = await self.users.replace_login_password_hash(
                user_id=user.id,
                expected_version=user.security_version,
                password_hash=replacement_hash,
            )
            if not hash_saved:
                await self.users.save_login_throttle(
                    state.throttle.record_failure(now, self.throttle_policy)
                )
                return None

        session = Session.start(uuid4(), user, now)
        session_token = self.session_token_issuer.issue(
            str(user.id), session.id, now, session.expiry.absolute_at
        )
        csrf_token = self.tokens.generate()
        await self.sessions.add(
            session,
            token_digest=self.hasher.digest(session_token),
            csrf_digest=self.hasher.digest(csrf_token),
        )
        return LoginResult(
            session_token=session_token,
            csrf_token=csrf_token,
            principal=AuthenticatedPrincipal(user.id, session.id),
            absolute_expires_at=session.expiry.absolute_at,
        )
