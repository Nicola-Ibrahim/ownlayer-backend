"""Resource capacity values, quota admission, and project defaults."""

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from hub.domain.errors import (
    DomainError,
    ResourceQuotaExceeded,
    ResourceQuotaUnconfigured,
    ResourceScopeMismatch,
)

if TYPE_CHECKING:
    from hub.domain.resources.resource import Resource


@dataclass(frozen=True, slots=True)
class Capacity:
    resources: int
    cpu_millis: int
    memory_bytes: int
    storage_bytes: int

    def __post_init__(self) -> None:
        values = (self.resources, self.cpu_millis, self.memory_bytes, self.storage_bytes)
        if any(
            isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in values
        ):
            raise DomainError("Capacity values must be non-negative integers.")

    def require_available(self, limit: Capacity, requested: Capacity) -> None:
        current = (self.resources, self.cpu_millis, self.memory_bytes, self.storage_bytes)
        maximum = (limit.resources, limit.cpu_millis, limit.memory_bytes, limit.storage_bytes)
        additions = (
            requested.resources,
            requested.cpu_millis,
            requested.memory_bytes,
            requested.storage_bytes,
        )
        if any(
            used + added > allowed
            for used, allowed, added in zip(current, maximum, additions, strict=True)
        ):
            raise ResourceQuotaExceeded("Resource quota would be exceeded.")


@dataclass(frozen=True, slots=True)
class ResourceAdmission:
    project_id: UUID
    environment_id: UUID | None
    target_id: str
    project_usage: Capacity
    project_exists: bool
    environment_exists: bool
    environment_maximum_lifetime_seconds: int | None
    project_limit: Capacity | None
    target_usage: Capacity
    target_limit: Capacity | None
    accepted_at: datetime

    def __post_init__(self) -> None:
        if (
            not isinstance(self.project_id, UUID)
            or (self.environment_id is not None and not isinstance(self.environment_id, UUID))
            or not isinstance(self.target_id, str)
            or not self.target_id
            or not isinstance(self.project_usage, Capacity)
            or not isinstance(self.target_usage, Capacity)
            or (self.project_limit is not None and not isinstance(self.project_limit, Capacity))
            or (self.target_limit is not None and not isinstance(self.target_limit, Capacity))
            or not isinstance(self.project_exists, bool)
            or not isinstance(self.environment_exists, bool)
            or (
                self.environment_maximum_lifetime_seconds is not None
                and (
                    isinstance(self.environment_maximum_lifetime_seconds, bool)
                    or not isinstance(self.environment_maximum_lifetime_seconds, int)
                    or self.environment_maximum_lifetime_seconds < 1
                )
            )
        ):
            raise DomainError("Resource admission facts are invalid.")
        if (
            not isinstance(self.accepted_at, datetime)
            or self.accepted_at.tzinfo is None
            or self.accepted_at.utcoffset() is None
        ):
            raise DomainError("Resource admission time must be timezone-aware.")

    def require_admissible(self, resource: Resource) -> Resource:
        if (
            resource.project_id != self.project_id
            or resource.environment_id != self.environment_id
            or self.environment_id is None
            or resource.specification.target_id != self.target_id
            or not self.project_exists
            or not self.environment_exists
            or self.environment_maximum_lifetime_seconds is None
        ):
            raise ResourceScopeMismatch("Resource admission facts do not match the request.")
        if self.project_limit is None or self.target_limit is None:
            raise ResourceQuotaUnconfigured("A project or target quota is not configured.")
        resource = resource.cap_maximum_lifetime_seconds(
            min(resource.lease.max_lifetime_seconds, self.environment_maximum_lifetime_seconds)
        )
        self.project_usage.require_available(self.project_limit, resource.specification.capacity)
        self.target_usage.require_available(self.target_limit, resource.specification.capacity)
        return resource


@dataclass(frozen=True, slots=True)
class ProjectQuotaConfiguration:
    default_capacity: Capacity = Capacity(3, 2000, 2147483648, 5368709120)
