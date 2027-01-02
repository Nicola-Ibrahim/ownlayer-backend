"""Password login and atomic session creation."""

import asyncio
from datetime import UTC, datetime
from typing import ClassVar, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from identity.application.interfaces.security import PasswordHasher, TokenGenerator, TokenHasher
from identity.application.interfaces.session_tokens import SessionTokenIssuer
from identity.application.interfaces.sessions import SessionRepository
from identity.application.interfaces.users import LoginAttemptState, UserRepository
from identity.domain.authentication.login_throttle import LoginThrottlePolicy
from identity.domain.session.session import Session
from identity.domain.user.username import Username


class LoginResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    session_token: str = Field(repr=False)
    csrf_token: str = Field(repr=False)
    principal: AuthenticatedPrincipal
    absolute_expires_at: datetime


class LoginRejectedOutcome(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    rejected: Literal[True] = True


class LoginCommand(BaseModel, Command[LoginResult | LoginRejectedOutcome]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(mode="public")

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)

    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=1024, repr=False)


@command_handler(LoginCommand)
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
        self._users = users
        self._sessions = sessions
        self._passwords = passwords
        self._tokens = tokens
        self._hasher = hasher
        self._session_token_issuer = session_token_issuer

    async def execute(self, command: LoginCommand) -> LoginResult | LoginRejectedOutcome:
        username = Username(command.username)
        credentials = await self._users.get_credentials_by_username(username)
        password_matches = await asyncio.to_thread(
            self._passwords.verify,
            password=command.password,
            encoded=credentials.password_hash if credentials is not None else None,
        )
        accepted = credentials is not None and credentials.user.accepts_credentials(
            password_matches=password_matches
        )
        replacement_hash = None
        if (
            credentials is not None
            and accepted
            and self._passwords.needs_rehash(credentials.password_hash)
        ):
            replacement_hash = await asyncio.to_thread(
                self._passwords.hash, password=command.password
            )

        now = datetime.now(UTC)
        state: LoginAttemptState = await self._users.load_login_attempt_state(
            username=username,
            username_digest=self._hasher.digest(username.value),
            now=now,
        )
        if state.throttle.is_locked(now):
            return LoginRejectedOutcome()

        current = state.credentials
        snapshot_matches = (
            credentials is not None
            and current is not None
            and current.user.id == credentials.user.id
            and current.user.security_version == credentials.user.security_version
            and current.password_hash == credentials.password_hash
        )
        if not accepted or not snapshot_matches or current is None:
            await self._users.save_login_throttle(
                state.throttle.record_failure(now=now, policy=LoginThrottlePolicy())
            )
            return LoginRejectedOutcome()

        await self._users.save_login_throttle(state.throttle.reset(now))
        user = current.user
        if replacement_hash is not None and not await self._users.replace_login_password_hash(
            user_id=user.id,
            expected_version=user.security_version,
            password_hash=replacement_hash,
        ):
            await self._users.save_login_throttle(
                state.throttle.record_failure(now=now, policy=LoginThrottlePolicy())
            )
            return LoginRejectedOutcome()

        session = Session.start(session_id=uuid4(), user=user, now=now)
        session_token = self._session_token_issuer.issue(
            subject=str(user.id),
            session_id=session.id,
            issued_at=now,
            expires_at=session.expiry.absolute_at,
        )
        csrf_token = self._tokens.generate()
        await self._sessions.add(
            session=session,
            token_digest=self._hasher.digest(session_token),
            csrf_digest=self._hasher.digest(csrf_token),
        )
        return LoginResult(
            session_token=session_token,
            csrf_token=csrf_token,
            principal=AuthenticatedPrincipal(user_id=user.id, session_id=session.id),
            absolute_expires_at=session.expiry.absolute_at,
        )
