"""Configuration consumed by Worker processes and their external providers."""

import os
import re
from enum import StrEnum
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from worker.providers.docker.registry_auth import is_aws_ecr_registry


class WorkerRole(StrEnum):
    APPLICATION = "application"
    PROVISIONING = "provisioning"


class WorkerRuntimeSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="WORKER_",
        env_ignore_empty=True,
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
        frozen=True,
    )

    role: WorkerRole = WorkerRole.APPLICATION


class WorkerSettings(BaseSettings):
    """Provider execution configuration owned by the Worker runtime."""

    model_config = SettingsConfigDict(
        env_prefix="WORKER_",
        env_ignore_empty=True,
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
        frozen=True,
    )

    environment: str = "dev"
    platform_installation_id: UUID | None = None

    server_verification_enabled: bool = False
    customer_server_execution_enabled: bool = False
    terraform_execution_enabled: bool = False
    source_control_enabled: bool = False
    hosting_enabled: bool = False
    delivery_enabled: bool = False
    local_provider_enabled: bool = False
    rds_provider_enabled: bool = False
    ec2_vm_provider_enabled: bool = False
    build_provider_enabled: bool = False
    deployment_provider_enabled: bool = False

    resource_key: SecretStr | None = Field(default=None, repr=False, min_length=32)
    resource_key_id: str | None = None
    customer_server_credential_key: SecretStr | None = Field(
        default=None, repr=False, min_length=32
    )
    customer_server_credential_key_id: str | None = None

    terraform_binary_path: Path = Path("/usr/local/bin/terraform")
    terraform_blueprint_path: Path = (
        Path(__file__).parent / "templates/terraform/aws-customer-vps/1.0.0"
    )
    customer_vps_playbook_path: Path = (
        Path(__file__).parent / "templates/ansible/customer-vps/1.0.0/configure_docker.yml"
    )
    build_execution_timeout_seconds: int = Field(
        default=1800,
        ge=1,
        le=14400,
    )

    docker_url: str = "unix:///var/run/docker.sock"
    docker_target_id: str = "local"
    docker_bind_host: str = "127.0.0.1"
    docker_tls_ca_pem: SecretStr | None = Field(
        default=None,
        repr=False,
    )
    docker_tls_certificate_pem: SecretStr | None = Field(
        default=None,
        repr=False,
    )
    docker_tls_private_key_pem: SecretStr | None = Field(
        default=None,
        repr=False,
    )
    postgres_image: str = "postgres:16"
    postgres_version: str = "16"
    advertised_host: str = "127.0.0.1"

    rds_region: str | None = None
    rds_target_id: str = "aws-rds"
    rds_postgres_version: str | None = None
    rds_instance_class: str | None = None
    rds_storage_gib: int | None = Field(
        default=None,
        ge=20,
    )
    rds_subnet_group: str | None = None
    rds_security_group_ids: tuple[str, ...] = ()
    rds_ca_certificate_pem: SecretStr | None = Field(
        default=None,
        repr=False,
    )
    ec2_vm_region: str | None = None
    ec2_vm_target_id: str = "aws-ec2"
    ec2_vm_image_id: str | None = None
    ec2_vm_image_owner_id: str | None = None
    ec2_vm_image_version: str | None = None
    ec2_vm_instance_type: str | None = None
    ec2_vm_subnet_id: str | None = None
    ec2_vm_security_group_ids: tuple[str, ...] = ()
    ec2_vm_allowed_peer_security_group_ids: tuple[str, ...] = ()
    ec2_vm_network_profile_id: str = "private"
    ec2_vm_instance_profile_arn: str | None = None
    ec2_vm_root_device_name: str | None = None
    ec2_vm_root_volume_gib: int | None = Field(
        default=None,
        gt=0,
    )

    build_docker_url: str | None = None
    build_target_isolated: bool = False
    build_tls_ca_pem: SecretStr | None = Field(
        default=None,
        repr=False,
    )
    build_tls_certificate_pem: SecretStr | None = Field(
        default=None,
        repr=False,
    )
    build_tls_private_key_pem: SecretStr | None = Field(
        default=None,
        repr=False,
    )
    build_registry: str | None = None
    build_registry_username: SecretStr | None = Field(
        default=None,
        repr=False,
    )
    build_registry_password: SecretStr | None = Field(
        default=None,
        repr=False,
    )
    build_target_max_resources: int | None = Field(
        default=None,
        gt=0,
    )
    build_target_max_cpu_millis: int | None = Field(
        default=None,
        gt=0,
    )
    build_target_max_memory_bytes: int | None = Field(
        default=None,
        gt=0,
    )

    deployment_target_id: str = "remote-workload"
    deployment_target_isolated: bool = False
    deployment_container_runtime: Literal["runsc", "kata"] | None = None
    deployment_docker_url: str | None = None
    deployment_tls_ca_pem: SecretStr | None = Field(
        default=None,
        repr=False,
    )
    deployment_tls_certificate_pem: SecretStr | None = Field(
        default=None,
        repr=False,
    )
    deployment_tls_private_key_pem: SecretStr | None = Field(
        default=None,
        repr=False,
    )
    deployment_registry: str | None = None
    deployment_registry_username: SecretStr | None = Field(
        default=None,
        repr=False,
    )
    deployment_registry_password: SecretStr | None = Field(
        default=None,
        repr=False,
    )
    deployment_ingress_domain: str | None = None
    deployment_ingress_container: str | None = None
    deployment_routing_key: SecretStr | None = Field(
        default=None,
        min_length=32,
        repr=False,
    )
    deployment_target_max_cpu_millis: int | None = Field(
        default=None,
        gt=0,
    )
    deployment_target_max_memory_bytes: int | None = Field(
        default=None,
        gt=0,
    )
    github_api_url: str = "https://api.github.com"
    github_app_id: str | None = None
    github_app_private_key: SecretStr | None = Field(
        default=None,
        repr=False,
    )

    @field_validator("docker_url")
    @classmethod
    def trusted_docker_transport(cls, value: str) -> str:
        if not value.startswith(("unix://", "https://")):
            raise ValueError("Docker must use a Unix socket or verified HTTPS transport")
        if value.startswith("https://"):
            from urllib.parse import urlsplit

            endpoint = urlsplit(value)
            if (
                not endpoint.hostname
                or endpoint.username is not None
                or endpoint.password is not None
                or endpoint.path not in {"", "/"}
                or endpoint.query
                or endpoint.fragment
            ):
                raise ValueError("Docker HTTPS endpoint must be an origin without credentials")
        return value

    @field_validator("build_docker_url")
    @classmethod
    def isolated_build_transport(cls, value: str | None) -> str | None:
        if value is None:
            return None
        from ipaddress import ip_address
        from urllib.parse import urlsplit

        endpoint = urlsplit(value)
        if (
            endpoint.scheme != "https"
            or not endpoint.hostname
            or endpoint.username is not None
            or endpoint.password is not None
            or endpoint.path not in {"", "/"}
            or endpoint.query
            or endpoint.fragment
            or endpoint.hostname.casefold() == "localhost"
            or endpoint.hostname.casefold().endswith(".localhost")
        ):
            raise ValueError("Image builder must use a separate HTTPS Docker host")
        try:
            address = ip_address(endpoint.hostname)
        except ValueError:
            return value
        if not address.is_private or any(
            (
                address.is_loopback,
                address.is_link_local,
                address.is_unspecified,
                address.is_multicast,
            )
        ):
            raise ValueError("Image builder IP address must be private and routable")
        return value

    @field_validator("deployment_docker_url")
    @classmethod
    def isolated_deployment_transport(cls, value: str | None) -> str | None:
        if value is None:
            return None
        from urllib.parse import urlsplit

        endpoint = urlsplit(value)
        if (
            endpoint.scheme != "https"
            or not endpoint.hostname
            or endpoint.username is not None
            or endpoint.password is not None
            or endpoint.path not in {"", "/"}
            or endpoint.query
            or endpoint.fragment
            or endpoint.hostname.casefold() == "localhost"
            or endpoint.hostname.casefold().endswith(".localhost")
        ):
            raise ValueError(
                "Deployment workload host must use an HTTPS origin without credentials"
            )
        return value

    @field_validator("postgres_version")
    @classmethod
    def valid_postgres_version(cls, value: str) -> str:
        if re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3})?", value) is None:
            raise ValueError("PostgreSQL version must be a major or major.minor version")
        return value

    @model_validator(mode="after")
    def approved_postgres_image_matches_version(self) -> WorkerSettings:
        image = self.postgres_image
        if (
            not image
            or image != image.strip()
            or any(character.isspace() or ord(character) < 32 for character in image)
        ):
            raise ValueError("Approved PostgreSQL image reference is invalid")
        if "@" in image:
            image_name, digest = image.rsplit("@", maxsplit=1)
            if re.fullmatch(r"sha256:[0-9a-f]{64}", digest) is None:
                raise ValueError("Approved PostgreSQL image digest is invalid")
        else:
            image_name = image
        last_component = image_name.rsplit("/", maxsplit=1)[-1]
        if ":" in last_component:
            image_version = last_component.rsplit(":", maxsplit=1)[-1]
            if not (
                image_version == self.postgres_version
                or image_version.startswith(self.postgres_version + ".")
                or image_version.startswith(self.postgres_version + "-")
            ):
                raise ValueError("Approved PostgreSQL image tag does not match its version")
        elif "@" not in image:
            raise ValueError("Approved PostgreSQL image must have a version tag or digest")
        return self

    @model_validator(mode="after")
    def valid_runtime_configuration(self) -> WorkerSettings:
        if (self.resource_key is None) != (self.resource_key_id is None):
            raise ValueError(
                "Worker resource credential key and key ID must be configured together"
            )
        if (self.customer_server_credential_key is None) != (
            self.customer_server_credential_key_id is None
        ):
            raise ValueError("Worker server credential key and key ID must be configured together")
        for key_id in (self.resource_key_id, self.customer_server_credential_key_id):
            if key_id is not None and re.fullmatch(r"[A-Za-z0-9._:-]{1,100}", key_id) is None:
                raise ValueError("Worker credential key ID is invalid")
        if self.server_verification_enabled and not self.customer_server_execution_enabled:
            raise ValueError("Enabled server verification requires customer server execution")
        if self.server_verification_enabled or self.customer_server_execution_enabled:
            if self.customer_server_credential_key is None:
                raise ValueError("Enabled customer server execution requires the credential key")
        if (
            self.local_provider_enabled or self.rds_provider_enabled or self.ec2_vm_provider_enabled
        ) and self.resource_key is None:
            raise ValueError("Enabled resource execution requires the resource credential key")
        if self.terraform_execution_enabled and (
            not self.terraform_binary_path.is_file()
            or not os.access(self.terraform_binary_path, os.X_OK)
            or not self.terraform_blueprint_path.is_dir()
            or not (self.terraform_blueprint_path / "main.tf").is_file()
            or not (self.terraform_blueprint_path / ".terraform.lock.hcl").is_file()
        ):
            raise ValueError("Enabled customer Terraform execution requires the pinned runtime")
        resource_providers_enabled = (
            self.local_provider_enabled or self.rds_provider_enabled or self.ec2_vm_provider_enabled
        )
        if resource_providers_enabled and self.platform_installation_id is None:
            raise ValueError("Enabled resource execution requires the platform installation ID")

        docker_tls = (
            self.docker_tls_ca_pem,
            self.docker_tls_certificate_pem,
            self.docker_tls_private_key_pem,
        )
        if self.docker_url.startswith("unix://"):
            if any(value is not None for value in docker_tls):
                raise ValueError("Docker TLS material is only valid for an HTTPS endpoint")
            from ipaddress import ip_address

            try:
                if not ip_address(self.docker_bind_host).is_loopback:
                    raise ValueError("Local Docker database bind host must be loopback")
            except ValueError as error:
                raise ValueError("Local Docker database bind host must be loopback") from error
        elif any(value is None for value in docker_tls):
            raise ValueError("HTTPS Docker access requires complete mutual TLS material")
        if self.docker_url.startswith("https://"):
            from ipaddress import IPv4Address, ip_address

            try:
                bind_address = ip_address(self.docker_bind_host)
                advertised_address = ip_address(self.advertised_host)
            except ValueError:
                raise ValueError("Remote Docker addresses must be private IP addresses") from None
            if any(
                not isinstance(address, IPv4Address)
                or not address.is_private
                or address.is_loopback
                or address.is_unspecified
                or address.is_link_local
                for address in (bind_address, advertised_address)
            ):
                raise ValueError("Remote Docker addresses must be private IP addresses")

        if self.rds_provider_enabled:
            required_rds = (
                self.rds_region,
                self.rds_postgres_version,
                self.rds_instance_class,
                self.rds_storage_gib,
                self.rds_subnet_group,
                self.rds_security_group_ids,
            )
            if any(value is None for value in required_rds):
                raise ValueError("Enabled AWS RDS provisioning requires complete Worker settings")
            if (
                re.fullmatch(r"[a-z]{2}(?:-[a-z0-9]+)+-[0-9]", self.rds_region or "") is None
                or re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3})?", self.rds_postgres_version or "")
                is None
                or re.fullmatch(r"db\.[a-z0-9.]+", self.rds_instance_class or "") is None
                or re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{0,254}", self.rds_subnet_group or "") is None
                or not self.rds_security_group_ids
                or len(set(self.rds_security_group_ids)) != len(self.rds_security_group_ids)
                or any(
                    re.fullmatch(r"sg-[0-9a-f]{8,17}", item) is None
                    for item in self.rds_security_group_ids
                )
            ):
                raise ValueError("AWS RDS Worker configuration is invalid")
        if self.rds_provider_enabled and self.rds_ca_certificate_pem is None:
            raise ValueError("Enabled AWS RDS provisioning requires the worker-only RDS CA bundle")
        if self.rds_ca_certificate_pem is not None and not all(
            marker in self.rds_ca_certificate_pem.get_secret_value()
            for marker in ("-----BEGIN CERTIFICATE-----", "-----END CERTIFICATE-----")
        ):
            raise ValueError("AWS RDS CA certificate is invalid")
        if self.ec2_vm_provider_enabled:
            required_ec2 = (
                self.ec2_vm_region,
                self.ec2_vm_image_id,
                self.ec2_vm_image_owner_id,
                self.ec2_vm_image_version,
                self.ec2_vm_instance_type,
                self.ec2_vm_subnet_id,
                self.ec2_vm_instance_profile_arn,
                self.ec2_vm_root_device_name,
                self.ec2_vm_root_volume_gib,
            )
            if any(value is None for value in required_ec2):
                raise ValueError("Enabled EC2 provisioning requires complete Worker settings")
            if (
                re.fullmatch(r"[a-z]{2}(?:-[a-z0-9]+)+-[0-9]", self.ec2_vm_region or "") is None
                or re.fullmatch(r"ami-[0-9a-f]{8,17}", self.ec2_vm_image_id or "") is None
                or re.fullmatch(r"[0-9]{12}", self.ec2_vm_image_owner_id or "") is None
                or re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,49}", self.ec2_vm_image_version or "")
                is None
                or re.fullmatch(r"[a-z][0-9][a-z0-9.]{0,20}", self.ec2_vm_instance_type or "")
                is None
                or re.fullmatch(r"subnet-[0-9a-f]{8,17}", self.ec2_vm_subnet_id or "") is None
                or re.fullmatch(
                    r"arn:aws(?:-[a-z]+){0,2}:iam::[0-9]{12}:instance-profile/"
                    r"[A-Za-z0-9+=,.@_/-]{1,128}",
                    self.ec2_vm_instance_profile_arn or "",
                )
                is None
                or re.fullmatch(r"/dev/[a-zA-Z0-9._/-]{1,120}", self.ec2_vm_root_device_name or "")
                is None
                or self.ec2_vm_root_volume_gib is None
                or not 8 <= self.ec2_vm_root_volume_gib <= 1024
                or len(set(self.ec2_vm_security_group_ids)) != len(self.ec2_vm_security_group_ids)
                or len(set(self.ec2_vm_allowed_peer_security_group_ids))
                != len(self.ec2_vm_allowed_peer_security_group_ids)
                or bool(
                    set(self.ec2_vm_security_group_ids)
                    & set(self.ec2_vm_allowed_peer_security_group_ids)
                )
                or any(
                    re.fullmatch(r"sg-[0-9a-f]{8,17}", item) is None
                    for item in (
                        *self.ec2_vm_security_group_ids,
                        *self.ec2_vm_allowed_peer_security_group_ids,
                    )
                )
            ):
                raise ValueError("EC2 virtual machine Worker target configuration is invalid")
        if self.build_provider_enabled and not self.build_target_isolated:
            raise ValueError("Image builds require an operator-confirmed dedicated isolated target")
        if self.deployment_provider_enabled and not self.deployment_target_isolated:
            raise ValueError("Application deployments require a dedicated workload target")
        if self.deployment_provider_enabled and self.deployment_container_runtime is None:
            raise ValueError(
                "Enabled deployments require an explicit runsc or kata sandbox runtime"
            )
        if self.deployment_provider_enabled and any(
            value is None
            for value in (
                self.deployment_docker_url,
                self.deployment_tls_ca_pem,
                self.deployment_tls_certificate_pem,
                self.deployment_tls_private_key_pem,
                self.deployment_registry,
                self.deployment_ingress_domain,
                self.deployment_ingress_container,
                self.deployment_routing_key,
                self.deployment_container_runtime,
                self.deployment_target_max_cpu_millis,
                self.deployment_target_max_memory_bytes,
            )
        ):
            raise ValueError("Enabled deployments require complete Worker workload settings")
        if self.build_provider_enabled and any(
            value is None
            for value in (
                self.build_docker_url,
                self.build_tls_ca_pem,
                self.build_tls_certificate_pem,
                self.build_tls_private_key_pem,
                self.build_registry,
                self.build_target_max_resources,
                self.build_target_max_cpu_millis,
                self.build_target_max_memory_bytes,
            )
        ):
            raise ValueError("Enabled image builds require complete Worker builder settings")
        for tls_values, endpoint, label in (
            (
                (
                    self.build_tls_ca_pem,
                    self.build_tls_certificate_pem,
                    self.build_tls_private_key_pem,
                ),
                self.build_docker_url,
                "Image builder",
            ),
            (
                (
                    self.deployment_tls_ca_pem,
                    self.deployment_tls_certificate_pem,
                    self.deployment_tls_private_key_pem,
                ),
                self.deployment_docker_url,
                "Deployment",
            ),
        ):
            present = tuple(value is not None for value in tls_values)
            if any(present) and not all(present):
                raise ValueError(f"{label} mutual TLS requires a CA, certificate, and key")
            if endpoint is None and any(present):
                raise ValueError(f"{label} TLS material requires its Docker endpoint")
            if endpoint is not None and not all(present):
                raise ValueError(f"{label} Docker endpoint requires complete mutual TLS material")
        for registry in (self.build_registry, self.deployment_registry):
            if registry is not None and (
                re.fullmatch(
                    r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)"
                    r"(?:\.(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?))*"
                    r"(?::([1-9][0-9]{0,4}))?",
                    registry,
                )
                is None
                or registry != registry.casefold()
                or len(registry) > 255
            ):
                raise ValueError("OCI registry host is invalid")
        if self.deployment_ingress_domain is not None:
            domain = self.deployment_ingress_domain.casefold().rstrip(".")
            labels = domain.split(".")
            if (
                len(domain) > 253
                or len(labels) < 2
                or domain.endswith((".localhost", ".local"))
                or any(
                    re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) is None
                    for label in labels
                )
            ):
                raise ValueError("Deployment ingress must use a valid DNS domain")
        if self.deployment_provider_enabled and self.deployment_target_id == self.docker_target_id:
            if self.deployment_docker_url != self.docker_url:
                raise ValueError("Shared database and workload targets need the same Docker Engine")
            if (
                self.deployment_tls_ca_pem != self.docker_tls_ca_pem
                or self.deployment_tls_certificate_pem != self.docker_tls_certificate_pem
                or self.deployment_tls_private_key_pem != self.docker_tls_private_key_pem
            ):
                raise ValueError(
                    "Shared Docker targets require the same Docker Engine and TLS identity"
                )
        elif self.deployment_provider_enabled and self.deployment_docker_url == self.docker_url:
            raise ValueError(
                "Shared database and workload Docker endpoints require matching target IDs"
            )
        if self.build_provider_enabled and self.build_docker_url == self.docker_url:
            raise ValueError("Image build and database endpoints must be separate")
        if (
            self.build_provider_enabled
            and self.deployment_provider_enabled
            and self.deployment_docker_url == self.build_docker_url
        ):
            raise ValueError("Build and workload Docker endpoints must be separate")
        for enabled, registry, username, password in (
            (
                self.build_provider_enabled,
                self.build_registry,
                self.build_registry_username,
                self.build_registry_password,
            ),
            (
                self.deployment_provider_enabled,
                self.deployment_registry,
                self.deployment_registry_username,
                self.deployment_registry_password,
            ),
        ):
            if enabled and registry is not None and is_aws_ecr_registry(registry):
                if username is not None or password is not None:
                    raise ValueError("AWS ECR authentication must use the Worker AWS identity")
            elif enabled and (username is None or password is None):
                raise ValueError("Non-ECR registries require a username and password")
        return self


class TaskiqSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TASKIQ_",
        env_ignore_empty=True,
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
        frozen=True,
        populate_by_name=True,
    )

    outbox_batch_size: int = Field(default=100, ge=1, le=1000)
    outbox_lease_seconds: int = Field(default=60, ge=1, le=3600)
    outbox_retry_delay_seconds: int = Field(default=5, ge=1, le=3600)
    outbox_poll_interval_seconds: float = Field(default=1, gt=0, le=60)
    recovery_rearm_seconds: int = Field(default=300, ge=30, le=86_400)
    retry_count: int = Field(default=5, ge=1, le=20)
    retry_delay_seconds: int = Field(default=5, ge=1, le=3600)
    retry_max_delay_seconds: int = Field(default=120, ge=1, le=86_400)
