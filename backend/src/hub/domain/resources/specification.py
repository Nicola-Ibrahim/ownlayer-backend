"""Shared sizing facts and typed provisioning specifications."""

import re
from dataclasses import dataclass

from hub.domain.errors import DomainError
from hub.domain.resources.capacity import Capacity


@dataclass(frozen=True, slots=True)
class ResourceSpecification:
    template_id: str
    version: str
    target_id: str
    size_id: str
    cpu_millis: int = 0
    memory_bytes: int = 0
    storage_bytes: int = 0
    storage_enforcement: str = "reservation_only"

    @property
    def capacity(self) -> Capacity:
        return Capacity(1, self.cpu_millis, self.memory_bytes, self.storage_bytes)

    def __post_init__(self) -> None:
        if not all(
            isinstance(value, str) and value and len(value) <= 100
            for value in (self.template_id, self.version, self.target_id, self.size_id)
        ):
            raise DomainError("Resource specification is invalid.")
        capacities = (self.cpu_millis, self.memory_bytes, self.storage_bytes)
        if (
            any(
                isinstance(value, bool) or not isinstance(value, int) or value < 0
                for value in capacities
            )
            or not isinstance(self.storage_enforcement, str)
            or self.storage_enforcement != "reservation_only"
        ):
            raise DomainError("Resource capacity is invalid.")
        if type(self) is ResourceSpecification:
            raise DomainError("Use a resource-kind specification for the selected template.")


@dataclass(frozen=True, slots=True)
class DatabaseSpecification(ResourceSpecification):
    """Validated sizing and engine version for a database resource."""

    def __post_init__(self) -> None:
        ResourceSpecification.__post_init__(self)
        if (
            self.template_id != "postgres"
            or re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3})?", self.version) is None
        ):
            raise DomainError(
                "Database resources require the PostgreSQL template and a supported "
                "PostgreSQL version."
            )


@dataclass(frozen=True, slots=True, kw_only=True)
class VirtualMachineSpecification(ResourceSpecification):
    """Immutable, operator-approved image and network profile for one VM request."""

    image_id: str
    image_owner_id: str
    network_profile_id: str

    def __post_init__(self) -> None:
        ResourceSpecification.__post_init__(self)
        if (
            self.template_id != "virtual-machine"
            or re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,49}", self.version) is None
            or not isinstance(self.image_id, str)
            or re.fullmatch(r"ami-[0-9a-f]{8,17}", self.image_id) is None
            or not isinstance(self.image_owner_id, str)
            or re.fullmatch(r"[0-9]{12}", self.image_owner_id) is None
            or not isinstance(self.network_profile_id, str)
            or re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,99}", self.network_profile_id) is None
        ):
            raise DomainError("Virtual-machine image or network profile is invalid.")
