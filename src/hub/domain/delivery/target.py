"""Approved target capacity for Hub-managed application deployments."""

from dataclasses import dataclass

from hub.domain.errors import DomainError
from hub.domain.resources.capacity import Capacity


@dataclass(frozen=True, slots=True)
class ApplicationDeploymentTarget:
    id: str
    name: str
    maximum_resources: int
    maximum_cpu_millis: int
    maximum_memory_bytes: int
    maximum_storage_bytes: int
    available: bool = True

    def __post_init__(self) -> None:
        if (
            not isinstance(self.id, str)
            or not self.id
            or self.id != self.id.strip()
            or not isinstance(self.name, str)
            or not self.name
            or self.name != self.name.strip()
            or any(
                isinstance(value, bool) or not isinstance(value, int) or value < 0
                for value in (
                    self.maximum_resources,
                    self.maximum_cpu_millis,
                    self.maximum_memory_bytes,
                    self.maximum_storage_bytes,
                )
            )
            or not isinstance(self.available, bool)
        ):
            raise DomainError("Application deployment target is invalid.")
        if not self.available:
            raise DomainError("Application deployment target is unavailable.")

    @property
    def capacity(self) -> Capacity:
        return Capacity(
            self.maximum_resources,
            self.maximum_cpu_millis,
            self.maximum_memory_bytes,
            self.maximum_storage_bytes,
        )
