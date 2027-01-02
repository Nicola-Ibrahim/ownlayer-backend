"""SQLAlchemy persistence for User and password setup state."""

from datetime import datetime
from typing import Any, cast
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from identity.application.interfaces.users import (
    LoginAttemptState,
    UserCredentials,
    UserProfile,
    UserRepository,
)
from identity.domain.authentication.login_throttle import LoginThrottle
from identity.domain.authentication.password_setup import PasswordSetup
from identity.domain.errors import IdentityValidationError
from identity.domain.user.profile import DisplayName
from identity.domain.user.user import User
from identity.domain.user.username import Username
from identity.infra.persistence.models.session import LoginThrottleRow
from identity.infra.persistence.models.user import PasswordSetupRow, UserRow


class SQLAlchemyUserRepository(UserRepository):
    """Persist user changes through the ACTION's shared SQLAlchemy session."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._locked_users: dict[UUID, UserRow] = {}
        self._locked_password_setups: dict[UUID, PasswordSetupRow] = {}

    async def get_profile(self, user_id: UUID) -> tuple[str, str | None] | None:
        row = await self._session.get(UserRow, user_id)
        if row is None:
            return None
        return row.username, row.display_name

    async def active_user_ids(self, user_ids: tuple[UUID, ...]) -> frozenset[UUID]:
        if not user_ids:
            return frozenset()
        rows = await self._session.scalars(
            select(UserRow.id).where(UserRow.id.in_(user_ids), UserRow.is_active.is_(True))
        )
        return frozenset(rows)

    async def lock_user_ids(self, user_ids: tuple[UUID, ...]) -> frozenset[UUID]:
        if not user_ids:
            return frozenset()
        rows = await self._session.scalars(
            select(UserRow.id)
            .where(UserRow.id.in_(user_ids))
            .order_by(UserRow.id)
            .with_for_update()
        )
        return frozenset(rows)

    async def profiles(self, user_ids: tuple[UUID, ...]) -> tuple[UserProfile, ...]:
        if not user_ids:
            return ()
        rows = await self._session.execute(
            select(UserRow.id, UserRow.username, UserRow.display_name, UserRow.is_active)
            .where(UserRow.id.in_(user_ids))
            .order_by(UserRow.id)
        )
        return tuple(UserProfile(*row) for row in rows)

    async def get_credentials_by_username(self, username: Username) -> UserCredentials | None:
        row = await self._session.scalar(select(UserRow).where(UserRow.username == username.value))
        return self._credentials(row)

    async def get_credentials_by_user_id(self, user_id: UUID) -> UserCredentials | None:
        row = await self._session.get(UserRow, user_id)
        return self._credentials(row)

    async def load_login_attempt_state(
        self,
        *,
        username: Username,
        username_digest: str,
        now: datetime,
    ) -> LoginAttemptState:
        user = await self._session.scalar(
            select(UserRow).where(UserRow.username == username.value).with_for_update()
        )
        await self._session.execute(
            insert(LoginThrottleRow)
            .values(username_digest=username_digest, failed_attempts=0, window_started_at=now)
            .on_conflict_do_nothing(index_elements=[LoginThrottleRow.username_digest])
        )
        throttle_row = await self._session.scalar(
            select(LoginThrottleRow)
            .where(LoginThrottleRow.username_digest == username_digest)
            .with_for_update()
        )
        if throttle_row is None:
            raise RuntimeError("Locked login throttle row disappeared")
        throttle = LoginThrottle(
            throttle_row.username_digest,
            throttle_row.failed_attempts,
            throttle_row.window_started_at,
            throttle_row.locked_until,
        )
        return LoginAttemptState(self._credentials(user), throttle)

    async def save_login_throttle(self, throttle: LoginThrottle) -> None:
        row = await self._session.get(LoginThrottleRow, throttle.username_digest)
        if row is None:
            raise RuntimeError("Locked login throttle row disappeared")
        row.failed_attempts = throttle.failed_attempts
        row.window_started_at = throttle.window_started_at
        row.locked_until = throttle.locked_until

    async def replace_login_password_hash(
        self, *, user_id: UUID, expected_version: int, password_hash: str
    ) -> bool:
        result = await self._session.execute(
            update(UserRow)
            .where(
                UserRow.id == user_id,
                UserRow.is_active.is_(True),
                UserRow.security_version == expected_version,
            )
            .values(password_hash=password_hash)
        )
        return cast(CursorResult[Any], result).rowcount == 1

    async def get_for_session(
        self, user_id: UUID, *, lock_for_update: bool = False, shared_lock: bool = False
    ) -> User | None:
        statement = select(UserRow).where(UserRow.id == user_id)
        if lock_for_update:
            statement = statement.with_for_update(read=shared_lock)
        row = await self._session.scalar(statement)
        if row is None:
            return None
        if lock_for_update:
            self._locked_users[user_id] = row
        return self._to_user(row)

    async def get_for_update(self, user_id: UUID) -> User | None:
        row = await self._session.scalar(
            select(UserRow).where(UserRow.id == user_id).with_for_update()
        )
        if row is None:
            return None
        self._locked_users[user_id] = row
        return self._to_user(row)

    async def add(self, user: User, password_hash: str) -> UUID:
        row = self._row_from_user(user)
        row.password_hash = password_hash
        self._session.add(row)
        try:
            await self._session.flush()
        except IntegrityError as error:
            diagnostic = getattr(error.orig, "diag", None)
            if getattr(diagnostic, "constraint_name", None) == "uq_users_username":
                raise IdentityValidationError("Username is already registered") from error
            raise
        return row.id

    async def save(self, user: User) -> None:
        row = self._locked_users.get(user.id)
        if row is None:
            raise ValueError("User must be loaded for update before it can be saved")
        self._apply_user(row, user)

    async def save_credentials(
        self, *, user: User, expected_version: int, password_hash: str
    ) -> bool:
        row = self._locked_users.get(user.id)
        if row is None:
            row = await self._session.scalar(
                select(UserRow).where(UserRow.id == user.id).with_for_update()
            )
        if (
            row is None
            or not row.is_active
            or row.security_version != expected_version
            or not user.is_active
            or user.security_version != expected_version + 1
        ):
            return False
        self._locked_users[user.id] = row
        # Credentials were prepared from a snapshot before password hashing. Only
        # update credential state so concurrent profile changes survive.
        row.security_version = user.security_version
        row.password_hash = password_hash
        return True

    async def add_password_setup(self, *, setup: PasswordSetup, digest: str) -> None:
        await self.invalidate_password_setups(setup.user_id, setup.issued_at)
        self._session.add(
            PasswordSetupRow(
                id=setup.id,
                user_id=setup.user_id,
                digest=digest,
                expires_at=setup.expires_at,
                created_at=setup.issued_at,
                consumed_at=setup.consumed_at,
                invalidated_at=setup.invalidated_at,
            )
        )

    async def load_password_setup_for_update(
        self, digest: str
    ) -> tuple[User, PasswordSetup] | None:
        user_id = await self._session.scalar(
            select(PasswordSetupRow.user_id).where(PasswordSetupRow.digest == digest)
        )
        if user_id is None:
            return None
        user_row = await self._session.get(UserRow, user_id, with_for_update=True)
        if user_row is None:
            return None
        setup_row = await self._session.scalar(
            select(PasswordSetupRow)
            .where(PasswordSetupRow.digest == digest, PasswordSetupRow.user_id == user_id)
            .with_for_update()
        )
        if setup_row is None:
            return None
        self._locked_users[user_id] = user_row
        self._locked_password_setups[setup_row.id] = setup_row
        return self._to_user(user_row), self._to_password_setup(setup_row)

    async def consume_password_setup(
        self, *, setup: PasswordSetup, user: User, password_hash: str
    ) -> None:
        setup_row = self._locked_password_setups.pop(setup.id, None)
        user_row = self._locked_users.get(user.id)
        if (
            setup_row is None
            or user_row is None
            or setup_row.user_id != user.id
            or setup_row.id != setup.id
            or not user_row.is_active
            or user_row.security_version + 1 != user.security_version
            or setup.consumed_at is None
            or setup.invalidated_at is not None
            or setup.consumed_at >= setup.expires_at
            or setup_row.consumed_at is not None
            or setup_row.invalidated_at is not None
        ):
            raise RuntimeError("Password setup must be loaded before persistence")
        setup_row.consumed_at = setup.consumed_at
        user_row.security_version = user.security_version
        user_row.password_hash = password_hash
        await self.invalidate_password_setups(user.id, setup.consumed_at)

    async def invalidate_password_setups(self, user_id: UUID, now: datetime) -> None:
        rows = await self._session.scalars(
            select(PasswordSetupRow)
            .where(
                PasswordSetupRow.user_id == user_id,
                PasswordSetupRow.consumed_at.is_(None),
                PasswordSetupRow.invalidated_at.is_(None),
            )
            .with_for_update()
        )
        for row in rows:
            setup = self._to_password_setup(row)
            invalidated = setup.invalidate(now=max(now, setup.issued_at))
            row.invalidated_at = invalidated.invalidated_at

    @classmethod
    def _credentials(cls, row: UserRow | None) -> UserCredentials | None:
        if row is None or row.password_hash is None:
            return None
        return UserCredentials(cls._to_user(row), row.password_hash)

    @staticmethod
    def _to_password_setup(row: PasswordSetupRow) -> PasswordSetup:
        return PasswordSetup(
            row.id,
            row.user_id,
            row.created_at,
            row.expires_at,
            row.consumed_at,
            row.invalidated_at,
        )

    @staticmethod
    def _row_from_user(user: User) -> UserRow:
        return UserRow(
            id=user.id,
            username=user.username.value,
            is_active=user.is_active,
            security_version=user.security_version,
            display_name=user.display_name.value if user.display_name is not None else None,
            created_at=user.created_at,
        )

    @staticmethod
    def _apply_user(row: UserRow, user: User) -> None:
        row.username = user.username.value
        row.is_active = user.is_active
        row.security_version = user.security_version
        row.display_name = user.display_name.value if user.display_name is not None else None

    @staticmethod
    def _to_user(row: UserRow) -> User:
        return User(
            row.id,
            Username(row.username),
            row.is_active,
            row.security_version,
            DisplayName(row.display_name) if row.display_name is not None else None,
            row.created_at,
        )
