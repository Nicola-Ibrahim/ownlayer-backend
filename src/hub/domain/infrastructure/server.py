"""A customer-owned Linux VPS and verified system inspection."""

import ipaddress
import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from hub.domain.errors import DomainError

_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_SSH_USER = re.compile(r"[a-z_][a-z0-9_-]{0,31}\Z")
_FINGERPRINT = re.compile(r"SHA256:[A-Za-z0-9+/]{43}\Z")
_DISTRIBUTION = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}\Z")
DEPLOYMENT_SSH_USERNAME = "developers-hub-deploy"
MAX_SSH_PRIVATE_KEY_LENGTH = 16_384


@dataclass(frozen=True, slots=True)
class SshPrivateKey:
    value: str = field(repr=False)

    def __post_init__(self) -> None:
        if (
            not isinstance(self.value, str)
            or not self.value.startswith("-----BEGIN ")
            or len(self.value) > MAX_SSH_PRIVATE_KEY_LENGTH
        ):
            raise DomainError("SSH private key is invalid.")


def _aware(value: datetime, field_name: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise DomainError(f"VPS server {field_name} must be timezone-aware.")


def _host(value: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise DomainError("VPS server host is invalid.")
    normalized = value.lower()
    try:
        address = ipaddress.ip_address(normalized)
    except ValueError:
        if (
            len(normalized) > 253
            or normalized.endswith(".")
            or normalized in {"localhost", "metadata.google.internal"}
            or normalized.endswith((".localhost", ".local", ".internal"))
        ):
            raise DomainError("VPS server host is invalid.") from None
        labels = normalized.split(".")
        if len(labels) < 2 or any(not _HOST_LABEL.fullmatch(label) for label in labels):
            raise DomainError("VPS server host is invalid.") from None
        return normalized
    if not address.is_global:
        raise DomainError("VPS server address must be globally routable.")
    return address.compressed


@dataclass(frozen=True, slots=True)
class VpsInspection:
    address: str
    operating_system: str
    distribution: str
    os_version: str
    architecture: str
    cpu_count: int
    memory_bytes: int
    available_storage_bytes: int
    docker_version: str | None

    def __post_init__(self) -> None:
        try:
            address = ipaddress.ip_address(self.address)
        except ValueError as error:
            raise DomainError("Verified VPS address is invalid.") from error
        if not address.is_global:
            raise DomainError("Verified VPS address must be globally routable.")
        if (
            self.operating_system != "Linux"
            or not isinstance(self.distribution, str)
            or not _DISTRIBUTION.fullmatch(self.distribution)
            or not isinstance(self.os_version, str)
            or not self.os_version
            or len(self.os_version) > 100
            or self.architecture not in {"x86_64", "aarch64", "arm64"}
            or any(
                isinstance(value, bool) or not isinstance(value, int) or value < 1
                for value in (self.cpu_count, self.memory_bytes, self.available_storage_bytes)
            )
            or (self.docker_version is not None and len(self.docker_version) > 200)
        ):
            raise DomainError("VPS system inspection is invalid or unsupported.")


class CustomerServerStatus(StrEnum):
    PENDING_VERIFICATION = "pending_verification"
    VERIFIED = "verified"
    DISCONNECTED = "disconnected"


@dataclass(frozen=True, slots=True)
class CustomerVps:
    id: UUID
    organization_id: UUID
    name: str
    hostname: str
    port: int
    username: str
    host_key_fingerprint: str
    status: CustomerServerStatus
    version: int
    created_at: datetime
    verified_at: datetime | None = None
    inspection: VpsInspection | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, UUID) or not isinstance(self.organization_id, UUID):
            raise DomainError("VPS server identities are invalid.")
        if (
            not isinstance(self.name, str)
            or not self.name
            or self.name != self.name.strip()
            or len(self.name) > 100
        ):
            raise DomainError("VPS server name is invalid.")
        if _host(self.hostname) != self.hostname:
            raise DomainError("VPS server host must be normalized.")
        if (
            isinstance(self.port, bool)
            or not isinstance(self.port, int)
            or not 1 <= self.port <= 65535
        ):
            raise DomainError("VPS server SSH port is invalid.")
        if not isinstance(self.username, str) or not _SSH_USER.fullmatch(self.username):
            raise DomainError("VPS management must use a dedicated non-root SSH account.")
        if self.username == "root":
            raise DomainError("VPS management must use a dedicated non-root SSH account.")
        if not isinstance(self.host_key_fingerprint, str) or not _FINGERPRINT.fullmatch(
            self.host_key_fingerprint
        ):
            raise DomainError("VPS SSH host-key fingerprint is invalid.")
        if not isinstance(self.status, CustomerServerStatus):
            raise DomainError("VPS server status is invalid.")
        if isinstance(self.version, bool) or not isinstance(self.version, int) or self.version < 0:
            raise DomainError("VPS server version is invalid.")
        _aware(self.created_at, "creation time")
        if self.verified_at is not None:
            _aware(self.verified_at, "verification time")
        if self.status is CustomerServerStatus.VERIFIED:
            if self.verified_at is None or not isinstance(self.inspection, VpsInspection):
                raise DomainError("A verified VPS requires its inspection facts.")
        elif self.status is CustomerServerStatus.PENDING_VERIFICATION and (
            self.verified_at is not None or self.inspection is not None
        ):
            raise DomainError("An unverified VPS cannot contain inspection facts.")
        if self.status is CustomerServerStatus.DISCONNECTED and self.version < 1:
            raise DomainError("A disconnected VPS must have a persisted lifecycle transition.")

    @classmethod
    def register(
        cls,
        *,
        server_id: UUID,
        organization_id: UUID,
        name: str,
        hostname: str,
        port: int,
        username: str,
        host_key_fingerprint: str,
        now: datetime,
    ) -> "CustomerVps":
        _aware(now, "creation time")
        return cls(
            id=server_id,
            organization_id=organization_id,
            name=name.strip() if isinstance(name, str) else name,
            hostname=_host(hostname),
            port=port,
            username=username,
            host_key_fingerprint=host_key_fingerprint,
            status=CustomerServerStatus.PENDING_VERIFICATION,
            version=0,
            created_at=now,
        )

    def confirm_verification(self, *, inspection: VpsInspection, now: datetime) -> "CustomerVps":
        if self.status is CustomerServerStatus.DISCONNECTED:
            raise DomainError("A disconnected VPS cannot be verified.")
        if not isinstance(inspection, VpsInspection):
            raise DomainError("VPS inspection facts are invalid.")
        _aware(now, "verification time")
        if now < self.created_at:
            raise DomainError("VPS verification cannot precede registration.")
        return replace(
            self,
            status=CustomerServerStatus.VERIFIED,
            version=self.version + 1,
            verified_at=now,
            inspection=inspection,
        )

    def disconnect(self) -> "CustomerVps":
        if self.status is CustomerServerStatus.DISCONNECTED:
            return self
        return replace(
            self,
            status=CustomerServerStatus.DISCONNECTED,
            version=self.version + 1,
            inspection=None,
        )

    def rotate_deployment_credential(self) -> "CustomerVps":
        if self.status is not CustomerServerStatus.VERIFIED:
            raise DomainError("Only a verified VPS can receive a deployment credential.")
        return replace(self, version=self.version + 1)
