"""Validated project environment identity."""

import ipaddress
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

from hub.domain.errors import DomainError

_NAME = re.compile(r"[a-z][a-z0-9_-]{0,63}\Z")
_DOMAIN_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
DEFAULT_ENVIRONMENT_LIFETIME_SECONDS = 86_400
MAX_ENVIRONMENT_LIFETIME_SECONDS = 2_592_000


@dataclass(frozen=True, slots=True)
class EnvironmentName:
    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.value, str) or not _NAME.fullmatch(self.value):
            raise DomainError("Environment name is invalid.")


@dataclass(frozen=True, slots=True)
class EnvironmentDomain:
    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.value, str) or not self.value or self.value != self.value.strip():
            raise DomainError("Environment domain is invalid.")
        normalized = self.value.lower()
        try:
            ipaddress.ip_address(normalized)
        except ValueError:
            pass
        else:
            raise DomainError("Persistent environment domains must use DNS names.")
        if (
            len(normalized) > 253
            or normalized.endswith(".")
            or "." not in normalized
            or normalized == "localhost"
            or normalized.endswith((".localhost", ".local", ".localdomain", ".internal"))
            or any(not _DOMAIN_LABEL.fullmatch(label) for label in normalized.split("."))
        ):
            raise DomainError("Environment domain must be a public DNS name.")
        object.__setattr__(self, "value", normalized)


class EnvironmentLifetime(StrEnum):
    EPHEMERAL = "ephemeral"
    PERSISTENT = "persistent"


@dataclass(frozen=True, slots=True)
class Environment:
    id: UUID
    project_id: UUID
    name: EnvironmentName
    maximum_lifetime_seconds: int | None = DEFAULT_ENVIRONMENT_LIFETIME_SECONDS
    lifetime: EnvironmentLifetime = EnvironmentLifetime.EPHEMERAL
    customer_server_id: UUID | None = None
    domain: EnvironmentDomain | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, UUID) or not isinstance(self.project_id, UUID):
            raise DomainError("Environment identities must be UUIDs.")
        if not isinstance(self.name, EnvironmentName):
            raise DomainError("Environment name is invalid.")
        if not isinstance(self.lifetime, EnvironmentLifetime):
            raise DomainError("Environment lifetime policy is invalid.")
        if (self.customer_server_id is None) != (self.domain is None):
            raise DomainError("Environment server and domain assignment must be complete.")
        if self.customer_server_id is not None and (
            not isinstance(self.customer_server_id, UUID)
            or self.lifetime is not EnvironmentLifetime.PERSISTENT
            or not isinstance(self.domain, EnvironmentDomain)
        ):
            raise DomainError("Only persistent environments can target a verified customer server.")
        if self.lifetime is EnvironmentLifetime.PERSISTENT:
            if self.maximum_lifetime_seconds is not None:
                raise DomainError("Persistent environments cannot have an automatic lifetime.")
        elif (
            isinstance(self.maximum_lifetime_seconds, bool)
            or not isinstance(self.maximum_lifetime_seconds, int)
            or not 1 <= self.maximum_lifetime_seconds <= MAX_ENVIRONMENT_LIFETIME_SECONDS
        ):
            raise DomainError(
                "Ephemeral environment lifetime must be between 1 second and 30 days."
            )

    def maximum_expiry(self, now: datetime) -> datetime:
        if self.lifetime is not EnvironmentLifetime.EPHEMERAL:
            raise DomainError("Persistent environments do not expire automatically.")
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise DomainError("Environment lifetime calculation requires a timezone-aware time.")
        assert self.maximum_lifetime_seconds is not None
        return now + timedelta(seconds=self.maximum_lifetime_seconds)

    def set_maximum_lifetime(self, seconds: int) -> Environment:
        if self.lifetime is not EnvironmentLifetime.EPHEMERAL:
            raise DomainError("Persistent environments do not have an expiration policy.")
        return Environment(
            self.id, self.project_id, self.name, seconds, EnvironmentLifetime.EPHEMERAL
        )

    def set_lifetime(self, lifetime: EnvironmentLifetime) -> Environment:
        if not isinstance(lifetime, EnvironmentLifetime):
            raise DomainError("Environment lifetime policy is invalid.")
        if lifetime is self.lifetime:
            return self
        if self.customer_server_id is not None:
            raise DomainError("Unassign the customer server before changing environment lifetime.")
        maximum_lifetime = (
            DEFAULT_ENVIRONMENT_LIFETIME_SECONDS
            if lifetime is EnvironmentLifetime.EPHEMERAL
            else None
        )
        return Environment(self.id, self.project_id, self.name, maximum_lifetime, lifetime)

    def assign_customer_server(self, *, server_id: UUID, domain: EnvironmentDomain) -> Environment:
        if self.lifetime is not EnvironmentLifetime.PERSISTENT:
            raise DomainError("Customer servers can only host persistent environments.")
        if not isinstance(server_id, UUID) or not isinstance(domain, EnvironmentDomain):
            raise DomainError("Persistent environment hosting assignment is invalid.")
        if self.customer_server_id == server_id and self.domain == domain:
            return self
        return Environment(
            id=self.id,
            project_id=self.project_id,
            name=self.name,
            maximum_lifetime_seconds=None,
            lifetime=EnvironmentLifetime.PERSISTENT,
            customer_server_id=server_id,
            domain=domain,
        )
