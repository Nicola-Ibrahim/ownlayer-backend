"""Registered user identity, profile, and security lifecycle."""

from dataclasses import dataclass, replace
from datetime import datetime
from uuid import UUID

from identity.domain.errors import IdentityValidationError
from identity.domain.user.profile import DisplayName
from identity.domain.user.username import Username


@dataclass(frozen=True, slots=True)
class User:
    id: UUID
    username: Username
    is_active: bool
    security_version: int
    display_name: DisplayName | None
    created_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.is_active, bool):
            raise IdentityValidationError("User account status must be boolean")
        if (
            isinstance(self.security_version, bool)
            or not isinstance(self.security_version, int)
            or self.security_version < 1
        ):
            raise IdentityValidationError("Security version must be a positive integer")
        if self.created_at.tzinfo is None or self.created_at.utcoffset() is None:
            raise IdentityValidationError("User creation time must be timezone-aware")

    @classmethod
    def register(cls, user_id: UUID, username: Username, now: datetime) -> User:
        return cls(user_id, username, True, 1, None, now)

    def activate(self) -> User:
        if self.is_active:
            return self
        return replace(self, is_active=True, security_version=self.security_version + 1)

    def deactivate(self) -> User:
        if not self.is_active:
            return self
        return replace(self, is_active=False, security_version=self.security_version + 1)

    def accepts_credentials(self, *, password_matches: bool) -> bool:
        return self.is_active and password_matches

    def credentials_changed(self) -> User:
        if not self.is_active:
            raise IdentityValidationError("A disabled user cannot change credentials")
        return replace(self, security_version=self.security_version + 1)

    def change_display_name(self, display_name: str | None) -> User:
        value = DisplayName(display_name) if display_name is not None else None
        return replace(self, display_name=value)
