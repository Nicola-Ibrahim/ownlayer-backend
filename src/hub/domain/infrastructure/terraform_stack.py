"""Approved customer-owned Terraform stacks and their configuration."""

import ipaddress
import re
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from hub.domain.errors import DomainError
from hub.domain.infrastructure.aws_connection import AwsConnectionStatus, AwsCustomerConnection

_STACK_NAME = re.compile(r"[a-z][a-z0-9-]{1,38}\Z")
_AWS_INSTANCE_TYPES = frozenset({"t3.small", "t3.medium", "t3.large", "t4g.small", "t4g.medium"})


def _aware(value: datetime) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise DomainError("Terraform lifecycle times must be timezone-aware.")


@dataclass(frozen=True, slots=True)
class AwsVpsStackConfiguration:
    """Narrow inputs for the versioned AWS FastAPI VPS blueprint."""

    ssh_public_key: str
    management_cidr: str
    network_cidr: str = "10.240.0.0/16"
    instance_type: str = "t3.medium"
    database_storage_gib: int = 100

    def __post_init__(self) -> None:
        if (
            not isinstance(self.ssh_public_key, str)
            or not self.ssh_public_key.startswith(("ssh-ed25519 ", "ssh-rsa ", "ecdsa-sha2-"))
            or len(self.ssh_public_key) > 16_384
            or "\n" in self.ssh_public_key
        ):
            raise DomainError("A valid SSH public key is required for customer access.")
        try:
            network = ipaddress.ip_network(self.management_cidr, strict=True)
        except ValueError as error:
            raise DomainError("AWS management CIDR must be a valid network.") from error
        if (
            network.version != 4
            or network.prefixlen < 16
            or self.management_cidr
            in {
                "0.0.0.0/0",
                "0.0.0.0/1",
            }
            or not network.is_global
        ):
            raise DomainError("AWS management ingress must be a restricted IPv4 network.")
        try:
            vpc_network = ipaddress.IPv4Network(self.network_cidr, strict=True)
        except ValueError as error:
            raise DomainError("AWS VPC CIDR must be a valid network.") from error
        rfc1918_networks: tuple[ipaddress.IPv4Network, ...] = (
            ipaddress.IPv4Network("10.0.0.0/8"),
            ipaddress.IPv4Network("172.16.0.0/12"),
            ipaddress.IPv4Network("192.168.0.0/16"),
        )
        if not 16 <= vpc_network.prefixlen <= 20 or not any(
            vpc_network.subnet_of(allowed) for allowed in rfc1918_networks
        ):
            raise DomainError("AWS VPC CIDR must be a private IPv4 network between /16 and /20.")
        if self.instance_type not in _AWS_INSTANCE_TYPES:
            raise DomainError("AWS VPS instance type is outside the supported allowlist.")
        if (
            isinstance(self.database_storage_gib, bool)
            or not isinstance(self.database_storage_gib, int)
            or not 20 <= self.database_storage_gib <= 1000
        ):
            raise DomainError("AWS database storage must be between 20 and 1000 GiB.")


class TerraformStackStatus(StrEnum):
    READY = "ready"
    APPLYING = "applying"
    FAILED = "failed"
    DISCONNECTED = "disconnected"


@dataclass(frozen=True, slots=True)
class TerraformStack:
    id: UUID
    organization_id: UUID
    connection_id: UUID
    name: str
    blueprint: str
    blueprint_version: str
    configuration: AwsVpsStackConfiguration
    status: TerraformStackStatus
    revision: int
    created_at: datetime
    updated_at: datetime
    version: int = 1
    active_run_id: UUID | None = None

    def __post_init__(self) -> None:
        if any(
            not isinstance(value, UUID)
            for value in (self.id, self.organization_id, self.connection_id)
        ):
            raise DomainError("Terraform stack identity is invalid.")
        if not isinstance(self.name, str) or not _STACK_NAME.fullmatch(self.name):
            raise DomainError("Terraform stack name must be a lowercase DNS label.")
        if self.blueprint != "aws-fastapi-vps-postgresql" or self.blueprint_version != "1.0.0":
            raise DomainError("Terraform stack blueprint is unsupported.")
        if not isinstance(self.configuration, AwsVpsStackConfiguration):
            raise DomainError("Terraform stack configuration is invalid.")
        if not isinstance(self.status, TerraformStackStatus):
            raise DomainError("Terraform stack status is invalid.")
        if (
            isinstance(self.revision, bool)
            or not isinstance(self.revision, int)
            or self.revision < 1
        ):
            raise DomainError("Terraform stack revision is invalid.")
        if isinstance(self.version, bool) or not isinstance(self.version, int) or self.version < 1:
            raise DomainError("Terraform stack version is invalid.")
        if self.active_run_id is not None and not isinstance(self.active_run_id, UUID):
            raise DomainError("Terraform stack active run identity is invalid.")
        _aware(self.created_at)
        _aware(self.updated_at)
        if self.updated_at < self.created_at:
            raise DomainError("Terraform stack update time precedes creation.")
        if (self.status is TerraformStackStatus.APPLYING) != (self.active_run_id is not None):
            raise DomainError("Terraform stack active run state is inconsistent.")

    @classmethod
    def create(
        cls,
        *,
        stack_id: UUID,
        organization_id: UUID,
        connection: AwsCustomerConnection,
        name: str,
        configuration: AwsVpsStackConfiguration,
        now: datetime,
    ) -> "TerraformStack":
        if connection.organization_id != organization_id:
            raise DomainError("AWS connection belongs to another organization.")
        if connection.status is not AwsConnectionStatus.VERIFIED:
            raise DomainError("Verify the AWS connection before creating a stack.")
        _aware(now)
        return cls(
            id=stack_id,
            organization_id=organization_id,
            connection_id=connection.id,
            name=name,
            blueprint="aws-fastapi-vps-postgresql",
            blueprint_version="1.0.0",
            configuration=configuration,
            status=TerraformStackStatus.READY,
            revision=1,
            created_at=now,
            updated_at=now,
            version=1,
        )

    def require_connection(self, connection: AwsCustomerConnection) -> None:
        if (
            connection.id != self.connection_id
            or connection.organization_id != self.organization_id
            or connection.status is not AwsConnectionStatus.VERIFIED
        ):
            raise DomainError("Terraform stack AWS connection is unavailable or unverified.")

    def begin_apply(
        self, *, run_id: UUID, connection: AwsCustomerConnection, now: datetime
    ) -> "TerraformStack":
        self.require_connection(connection)
        if self.status is TerraformStackStatus.DISCONNECTED:
            raise DomainError("A disconnected Terraform stack cannot be applied.")
        if self.active_run_id is not None or not isinstance(run_id, UUID):
            raise DomainError("Terraform stack already has an active run.")
        _aware(now)
        return replace(
            self,
            status=TerraformStackStatus.APPLYING,
            active_run_id=run_id,
            updated_at=now,
            version=self.version + 1,
        )

    def finish_apply(self, *, run_id: UUID, succeeded: bool, now: datetime) -> "TerraformStack":
        if self.status is not TerraformStackStatus.APPLYING or self.active_run_id != run_id:
            raise DomainError("Terraform apply does not own the active stack run.")
        _aware(now)
        return replace(
            self,
            status=TerraformStackStatus.READY if succeeded else TerraformStackStatus.FAILED,
            active_run_id=None,
            updated_at=now,
            version=self.version + 1,
        )

    def disconnect(self, *, now: datetime) -> "TerraformStack":
        if self.status is TerraformStackStatus.DISCONNECTED:
            return self
        if self.active_run_id is not None:
            raise DomainError("A Terraform stack cannot disconnect during an active run.")
        _aware(now)
        return replace(
            self,
            status=TerraformStackStatus.DISCONNECTED,
            updated_at=now,
            version=self.version + 1,
        )
