"""Operator-approved infrastructure targets and their supported capabilities."""

import re
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum

from hub.domain.errors import DomainError
from hub.domain.resources.capacity import Capacity

_TARGET_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,99}\Z")


class InfrastructureProvider(StrEnum):
    DOCKER = "docker"
    AWS_EC2 = "aws_ec2"
    AWS_RDS = "aws_rds"


class TargetCapability(StrEnum):
    POSTGRES_DATABASE = "postgres_database"
    VIRTUAL_MACHINE = "virtual_machine"
    IMAGE_BUILD = "image_build"
    CONTAINER_DEPLOYMENT = "container_deployment"


@dataclass(frozen=True, slots=True)
class InfrastructureTarget:
    id: str
    name: str
    provider: InfrastructureProvider
    capabilities: frozenset[TargetCapability]
    available: bool
    configuration_reference: str
    capacity: Capacity
    provisioning_timeout: timedelta = timedelta(minutes=5)

    def __post_init__(self) -> None:
        if (
            not isinstance(self.id, str)
            or not _TARGET_ID.fullmatch(self.id)
            or not isinstance(self.name, str)
            or not self.name.strip()
            or self.name != self.name.strip()
            or len(self.name) > 100
            or not isinstance(self.provider, InfrastructureProvider)
            or not isinstance(self.capabilities, frozenset)
            or not isinstance(self.available, bool)
            or not isinstance(self.configuration_reference, str)
            or not self.configuration_reference
            or not self.configuration_reference.isascii()
            or not isinstance(self.capacity, Capacity)
            or not isinstance(self.provisioning_timeout, timedelta)
            or self.provisioning_timeout < timedelta(minutes=5)
            or self.provisioning_timeout > timedelta(hours=2)
            or any(not isinstance(item, TargetCapability) for item in self.capabilities)
        ):
            raise DomainError("Infrastructure target configuration is invalid.")

    def require(self, capability: TargetCapability) -> None:
        if not isinstance(capability, TargetCapability):
            raise DomainError("Infrastructure target capability is invalid.")
        if not self.available or capability not in self.capabilities:
            raise InfrastructureTargetUnavailable(
                f"Target '{self.id}' is unavailable for {capability.value}."
            )


class InfrastructureTargetUnavailable(DomainError):
    code = "infrastructure_target_unavailable"
