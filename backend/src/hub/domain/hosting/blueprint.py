"""Versioned, reviewed hosting blueprints and their customer parameters."""

import ipaddress
import re
from dataclasses import dataclass
from uuid import UUID

from hub.domain.errors import DomainError

_DOMAIN_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_SSH_FINGERPRINT = re.compile(r"SHA256:[A-Za-z0-9+/]{43}\Z")


@dataclass(frozen=True, slots=True)
class ApplicationTemplate:
    id: str
    version: str
    name: str

    def __post_init__(self) -> None:
        _validate_template_revision(self.id, self.version, self.name)


@dataclass(frozen=True, slots=True)
class InfrastructureTemplate:
    id: str
    version: str
    name: str

    def __post_init__(self) -> None:
        _validate_template_revision(self.id, self.version, self.name)


@dataclass(frozen=True, slots=True)
class DeploymentConfiguration:
    id: str
    version: str
    name: str

    def __post_init__(self) -> None:
        _validate_template_revision(self.id, self.version, self.name)


@dataclass(frozen=True, slots=True)
class HostingBlueprint:
    id: str
    version: str
    name: str
    description: str
    application: ApplicationTemplate
    infrastructure: InfrastructureTemplate
    deployment: DeploymentConfiguration

    def __post_init__(self) -> None:
        if (
            not isinstance(self.id, str)
            or not self.id
            or not isinstance(self.version, str)
            or not self.version
            or not isinstance(self.name, str)
            or not self.name
            or not isinstance(self.description, str)
            or not self.description
            or not isinstance(self.application, ApplicationTemplate)
            or not isinstance(self.infrastructure, InfrastructureTemplate)
            or not isinstance(self.deployment, DeploymentConfiguration)
        ):
            raise DomainError("Hosting blueprint is unsupported.")


def _validate_template_revision(identifier: str, version: str, name: str) -> None:
    if (
        not isinstance(identifier, str)
        or not identifier
        or not isinstance(version, str)
        or not version
        or not isinstance(name, str)
        or not name
    ):
        raise DomainError("Hosting template identity is invalid.")


FASTAPI_APPLICATION_TEMPLATE = ApplicationTemplate(
    id="fastapi",
    version="1.0.0",
    name="FastAPI application",
)

CUSTOMER_VPS_INFRASTRUCTURE_TEMPLATE = InfrastructureTemplate(
    id="customer-vps",
    version="1.0.0",
    name="Customer-owned VPS",
)

DOCKER_COMPOSE_DEPLOYMENT_CONFIGURATION_V1_0 = DeploymentConfiguration(
    id="docker-compose-caddy-github-actions",
    version="1.0.0",
    name="Docker Compose with Caddy and GitHub Actions",
)

DOCKER_COMPOSE_DEPLOYMENT_CONFIGURATION = DeploymentConfiguration(
    id="docker-compose-caddy-github-actions",
    version="1.1.0",
    name="Docker Compose with Caddy and GitHub Actions",
)

DOCKER_COMPOSE_DEPLOYMENT_CONFIGURATION_V1_2 = DeploymentConfiguration(
    id="docker-compose-caddy-github-actions",
    version="1.2.0",
    name="Docker Compose with Caddy and GitHub Actions",
)

FASTAPI_VPS_POSTGRESQL_V1_0 = HostingBlueprint(
    id="fastapi-vps-postgresql",
    version="1.0.0",
    name="FastAPI on customer VPS with PostgreSQL",
    description=(
        "A customer-owned Docker Compose deployment with separate persistent development "
        "and production environments, PostgreSQL, HTTPS routing, health checks, and backups."
    ),
    application=FASTAPI_APPLICATION_TEMPLATE,
    infrastructure=CUSTOMER_VPS_INFRASTRUCTURE_TEMPLATE,
    deployment=DOCKER_COMPOSE_DEPLOYMENT_CONFIGURATION_V1_0,
)

FASTAPI_VPS_POSTGRESQL = HostingBlueprint(
    id="fastapi-vps-postgresql",
    version="1.1.0",
    name="FastAPI on customer VPS with PostgreSQL",
    description=(
        "A customer-owned Docker Compose deployment with separate persistent development "
        "and production environments, PostgreSQL, HTTPS routing, health checks, and backups."
    ),
    application=FASTAPI_APPLICATION_TEMPLATE,
    infrastructure=CUSTOMER_VPS_INFRASTRUCTURE_TEMPLATE,
    deployment=DOCKER_COMPOSE_DEPLOYMENT_CONFIGURATION,
)

FASTAPI_VPS_POSTGRESQL_V1_2 = HostingBlueprint(
    id="fastapi-vps-postgresql",
    version="1.2.0",
    name="FastAPI on customer VPS with PostgreSQL",
    description=(
        "A customer-owned Docker Compose deployment with separate persistent development "
        "and production environments, PostgreSQL, HTTPS routing, health checks, and backups."
    ),
    application=FASTAPI_APPLICATION_TEMPLATE,
    infrastructure=CUSTOMER_VPS_INFRASTRUCTURE_TEMPLATE,
    deployment=DOCKER_COMPOSE_DEPLOYMENT_CONFIGURATION_V1_2,
)

SUPPORTED_FASTAPI_VPS_POSTGRESQL = (
    FASTAPI_VPS_POSTGRESQL_V1_0,
    FASTAPI_VPS_POSTGRESQL,
    FASTAPI_VPS_POSTGRESQL_V1_2,
)


@dataclass(frozen=True, slots=True)
class HostingBlueprintParameters:
    service_id: UUID
    development_environment_id: UUID
    production_environment_id: UUID
    development_server_id: UUID
    production_server_id: UUID
    development_domain: str
    production_domain: str
    development_host_key_fingerprint: str
    production_host_key_fingerprint: str
    service_configuration_revision: int | None = None

    def __post_init__(self) -> None:
        identities = (
            self.service_id,
            self.development_environment_id,
            self.production_environment_id,
            self.development_server_id,
            self.production_server_id,
        )
        if any(not isinstance(value, UUID) for value in identities):
            raise DomainError("Hosting blueprint resource identities are invalid.")
        if self.service_configuration_revision is not None and (
            isinstance(self.service_configuration_revision, bool)
            or not isinstance(self.service_configuration_revision, int)
            or self.service_configuration_revision < 1
        ):
            raise DomainError("Hosting service configuration revision is invalid.")
        if self.development_environment_id == self.production_environment_id:
            raise DomainError("Development and production environments must be distinct.")
        if self.development_server_id == self.production_server_id:
            raise DomainError("Development and production servers must be distinct.")
        if any(
            not isinstance(value, str) or not _SSH_FINGERPRINT.fullmatch(value)
            for value in (
                self.development_host_key_fingerprint,
                self.production_host_key_fingerprint,
            )
        ):
            raise DomainError("Hosting server SSH host-key fingerprints are invalid.")
        development = _domain(self.development_domain)
        production = _domain(self.production_domain)
        if development == production:
            raise DomainError("Development and production domains must be distinct.")
        object.__setattr__(self, "development_domain", development)
        object.__setattr__(self, "production_domain", production)


def _domain(value: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise DomainError("Hosting domain name is invalid.")
    normalized = value.lower()
    try:
        ipaddress.ip_address(normalized)
    except ValueError:
        pass
    else:
        raise DomainError("Hosting domains must use DNS names, not IP addresses.")
    if (
        len(normalized) > 253
        or normalized.endswith(".")
        or "." not in normalized
        or normalized == "localhost"
        or normalized.endswith((".localhost", ".local", ".localdomain", ".internal"))
        or any(not _DOMAIN_LABEL.fullmatch(label) for label in normalized.split("."))
    ):
        raise DomainError("Hosting domain name must be a valid public DNS name.")
    return normalized
