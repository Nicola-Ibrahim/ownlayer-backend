"""User persistence contract and its focused read projections."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from identity.domain.authentication.login_throttle import LoginThrottle
from identity.domain.authentication.password_setup import PasswordSetup
from identity.domain.user.user import User
from identity.domain.user.username import Username


@dataclass(frozen=True, slots=True)
class UserCredentials:
    user: User
    password_hash: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class LoginAttemptState:
    credentials: UserCredentials | None
    throttle: LoginThrottle


@dataclass(frozen=True, slots=True)
class UserProfile:
    user_id: UUID
    username: str
    display_name: str | None
    active: bool


class UserRepository(ABC):
    @abstractmethod
    async def active_user_ids(self, user_ids: tuple[UUID, ...]) -> frozenset[UUID]: ...

    @abstractmethod
    async def lock_user_ids(self, user_ids: tuple[UUID, ...]) -> frozenset[UUID]: ...

    @abstractmethod
    async def profiles(self, user_ids: tuple[UUID, ...]) -> tuple[UserProfile, ...]: ...

    @abstractmethod
    async def get_profile(self, user_id: UUID) -> tuple[str, str | None] | None: ...

    @abstractmethod
    async def get_credentials_by_username(self, username: Username) -> UserCredentials | None: ...

    @abstractmethod
    async def get_credentials_by_user_id(self, user_id: UUID) -> UserCredentials | None: ...

    @abstractmethod
    async def load_login_attempt_state(
        self,
        *,
        username: Username,
        username_digest: str,
        now: datetime,
    ) -> LoginAttemptState: ...

    @abstractmethod
    async def save_login_throttle(self, throttle: LoginThrottle) -> None: ...

    @abstractmethod
    async def replace_login_password_hash(
        self, *, user_id: UUID, expected_version: int, password_hash: str
    ) -> bool: ...

    @abstractmethod
    async def get_for_session(
        self, user_id: UUID, *, lock_for_update: bool = False, shared_lock: bool = False
    ) -> User | None: ...

    @abstractmethod
    async def get_for_update(self, user_id: UUID) -> User | None: ...

    @abstractmethod
    async def add(self, user: User, password_hash: str) -> UUID: ...

    @abstractmethod
    async def save(self, user: User) -> None: ...

    @abstractmethod
    async def save_credentials(
        self,
        *,
        user: User,
        expected_version: int,
        password_hash: str,
    ) -> bool: ...

    @abstractmethod
    async def add_password_setup(self, *, setup: PasswordSetup, digest: str) -> None: ...

    @abstractmethod
    async def load_password_setup_for_update(
        self, digest: str
    ) -> tuple[User, PasswordSetup] | None: ...

    @abstractmethod
    async def consume_password_setup(
        self, *, setup: PasswordSetup, user: User, password_hash: str
    ) -> None: ...

    @abstractmethod
    async def invalidate_password_setups(self, user_id: UUID, now: datetime) -> None: ...
