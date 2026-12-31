"""Validated, provider-neutral settings for building and running one service."""

import re
from dataclasses import dataclass, field
from uuid import UUID

from hub.domain.errors import DomainError

_SERVICE_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_TARGET_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,99}\Z")
_DATABASE_VERSION = re.compile(r"[0-9]{1,3}(?:\.[0-9]{1,3})?\Z")
_HEALTH_PATH = re.compile(r"/(?:[A-Za-z0-9._~!$&'()*+,;=:@/-]|%[0-9A-Fa-f]{2})*\Z")


def _repository_path(value: str, field: str, *, allow_dot: bool = False) -> None:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 255
        or "\\" in value
        or ":" in value
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
        or value.startswith("/")
        or value.endswith("/")
        or any(part in {"", ".."} for part in value.split("/"))
        or (value == "." and not allow_dot)
        or (value != "." and any(part in {".", ""} for part in value.split("/")))
    ):
        raise DomainError(f"Deployment {field} must be a safe repository-relative path.")


@dataclass(frozen=True, slots=True)
class ApplicationResources:
    cpu_millis: int
    memory_bytes: int

    def __post_init__(self) -> None:
        if (
            isinstance(self.cpu_millis, bool)
            or not isinstance(self.cpu_millis, int)
            or self.cpu_millis < 1
            or isinstance(self.memory_bytes, bool)
            or not isinstance(self.memory_bytes, int)
            or self.memory_bytes < 1
        ):
            raise DomainError("Deployment CPU and memory requests must be positive integers.")


@dataclass(frozen=True, slots=True)
class ApplicationHealthCheck:
    path: str
    timeout_seconds: int = 5

    def __post_init__(self) -> None:
        if (
            not isinstance(self.path, str)
            or not _HEALTH_PATH.fullmatch(self.path)
            or self.path.startswith("//")
            or "?" in self.path
            or "#" in self.path
            or len(self.path) > 1024
        ):
            raise DomainError("Deployment health-check path is invalid.")
        if (
            isinstance(self.timeout_seconds, bool)
            or not isinstance(self.timeout_seconds, int)
            or not 1 <= self.timeout_seconds <= 120
        ):
            raise DomainError("Deployment health-check timeout is invalid.")


@dataclass(frozen=True, slots=True)
class DatabaseDependency:
    kind: str
    version: str

    def __post_init__(self) -> None:
        if (
            self.kind != "postgres"
            or not isinstance(self.version, str)
            or not _DATABASE_VERSION.fullmatch(self.version)
        ):
            raise DomainError("Deployment database dependency is unsupported.")


@dataclass(frozen=True, slots=True)
class SecretReference:
    id: UUID

    def __post_init__(self) -> None:
        if not isinstance(self.id, UUID):
            raise DomainError("Deployment secret must be referenced by an opaque UUID.")


@dataclass(frozen=True, slots=True)
class RuntimeVariable:
    name: str
    public_value: str | None = field(default=None, repr=False)
    secret_reference: SecretReference | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not re.fullmatch(r"[A-Z_][A-Z0-9_]{0,127}", self.name):
            raise DomainError("Deployment environment variable name is invalid.")
        has_literal = self.public_value is not None
        has_reference = self.secret_reference is not None
        if has_literal == has_reference:
            raise DomainError(
                "Deployment variable requires exactly one literal or secret reference."
            )
        if has_literal and (
            not isinstance(self.public_value, str)
            or len(self.public_value) > 4096
            or any(ord(char) < 32 or ord(char) == 127 for char in self.public_value)
        ):
            raise DomainError("Deployment public environment variable value is invalid.")
        if has_reference and not isinstance(self.secret_reference, SecretReference):
            raise DomainError("Deployment environment secret reference is invalid.")


@dataclass(frozen=True, slots=True)
class DeploymentSpecification:
    service_name: str
    dockerfile: str
    build_context: str
    port: int
    health_check: ApplicationHealthCheck
    resources: ApplicationResources
    dependencies: tuple[DatabaseDependency, ...]
    environment: tuple[RuntimeVariable, ...]
    preview_enabled: bool
    preview_lifetime_hours: int | None
    target_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.service_name, str) or not _SERVICE_NAME.fullmatch(self.service_name):
            raise DomainError("Deployment service name is invalid.")
        _repository_path(self.dockerfile, "Dockerfile path")
        _repository_path(self.build_context, "build context", allow_dot=True)
        if (
            isinstance(self.port, bool)
            or not isinstance(self.port, int)
            or not 1 <= self.port <= 65535
        ):
            raise DomainError("Deployment application port is invalid.")
        if not isinstance(self.health_check, ApplicationHealthCheck):
            raise DomainError("Deployment health check is invalid.")
        if not isinstance(self.resources, ApplicationResources):
            raise DomainError("Deployment resource requirements are invalid.")
        if not isinstance(self.dependencies, tuple) or any(
            not isinstance(item, DatabaseDependency) for item in self.dependencies
        ):
            raise DomainError("Deployment dependencies must be an immutable supported tuple.")
        if len({(item.kind, item.version) for item in self.dependencies}) != len(self.dependencies):
            raise DomainError("Deployment dependencies must be unique.")
        if not isinstance(self.environment, tuple) or any(
            not isinstance(item, RuntimeVariable) for item in self.environment
        ):
            raise DomainError("Deployment environment must be an immutable tuple of variables.")
        if len({item.name for item in self.environment}) != len(self.environment):
            raise DomainError("Deployment environment variable names must be unique.")
        if not isinstance(self.preview_enabled, bool):
            raise DomainError("Deployment preview setting is invalid.")
        if self.preview_enabled:
            if (
                isinstance(self.preview_lifetime_hours, bool)
                or not isinstance(self.preview_lifetime_hours, int)
                or not 1 <= self.preview_lifetime_hours <= 720
            ):
                raise DomainError(
                    "Enabled preview deployments require a lifetime from 1 to 720 hours."
                )
        elif self.preview_lifetime_hours is not None:
            raise DomainError("A preview lifetime is only valid when previews are enabled.")
        if self.target_id is not None and (
            not isinstance(self.target_id, str) or not _TARGET_ID.fullmatch(self.target_id)
        ):
            raise DomainError("Deployment target identity is invalid.")
        if self.build_context != "." and not self.dockerfile.startswith(self.build_context + "/"):
            raise DomainError("Deployment Dockerfile must be inside its build context.")
