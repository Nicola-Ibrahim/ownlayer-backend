"""Runtime configuration for Backend services."""

import re
from typing import Literal
from uuid import UUID

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class BackendSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BACKEND_",
        env_ignore_empty=True,
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
        frozen=True,
        populate_by_name=True,
    )

    environment: Literal["local", "test", "server"]
    token_pepper: SecretStr = Field(min_length=32)
    platform_installation_id: UUID | None = None
    resource_key: SecretStr | None = None
    resource_key_id: str
    customer_server_credential_key: SecretStr | None = None
    customer_server_credential_key_id: str | None = None
    customer_server_execution_enabled: bool = False
    server_verification_execution_enabled: bool = False
    terraform_execution_enabled: bool = False
    github_app_id: str | None = None
    github_app_private_key: SecretStr | None = None
    github_app_slug: str | None = None
    github_client_id: str | None = None
    github_client_secret: SecretStr | None = None
    github_callback_url: str | None = None
    github_webhook_secret: SecretStr | None = Field(default=None, min_length=32)
    docker_target_id: str = "local"
    docker_target_name: str = "Configured Docker"
    postgres_version: str
    local_provider_enabled: bool
    local_target_max_resources: int = Field(gt=0)
    local_target_max_cpu_millis: int = Field(gt=0)
    local_target_max_memory_bytes: int = Field(gt=0)
    local_target_max_storage_bytes: int = Field(gt=0)
    rds_provider_enabled: bool = False
    rds_target_id: str = "aws-rds"
    rds_target_name: str = "AWS RDS PostgreSQL"
    rds_postgres_version: str | None = None
    rds_instance_class: str | None = None
    rds_storage_gib: int | None = Field(default=None, ge=20)
    rds_cpu_millis: int | None = Field(default=None, gt=0)
    rds_memory_bytes: int | None = Field(default=None, gt=0)
    rds_target_max_resources: int | None = Field(default=None, gt=0)
    rds_target_max_cpu_millis: int | None = Field(default=None, gt=0)
    rds_target_max_memory_bytes: int | None = Field(default=None, gt=0)
    rds_target_max_storage_bytes: int | None = Field(default=None, gt=0)
    ec2_vm_provider_enabled: bool = False
    ec2_vm_target_id: str = "aws-ec2"
    ec2_vm_target_name: str = "AWS EC2 virtual machines"
    ec2_vm_image_id: str | None = None
    ec2_vm_image_owner_id: str | None = None
    ec2_vm_image_version: str | None = None
    ec2_vm_instance_type: str | None = None
    ec2_vm_network_profile_id: str = "private"
    ec2_vm_root_volume_gib: int | None = Field(default=None, gt=0)
    ec2_vm_cpu_millis: int | None = Field(default=None, gt=0)
    ec2_vm_memory_bytes: int | None = Field(default=None, gt=0)
    ec2_vm_target_max_resources: int | None = Field(default=None, gt=0)
    ec2_vm_target_max_cpu_millis: int | None = Field(default=None, gt=0)
    ec2_vm_target_max_memory_bytes: int | None = Field(default=None, gt=0)
    ec2_vm_target_max_storage_bytes: int | None = Field(default=None, gt=0)
    build_provider_enabled: bool = False
    build_target_id: str = "isolated-builder"
    build_target_name: str = "Isolated image builder"
    build_target_max_resources: int | None = Field(default=None, gt=0)
    build_target_max_cpu_millis: int | None = Field(default=None, gt=0)
    build_target_max_memory_bytes: int | None = Field(default=None, gt=0)
    build_target_max_storage_bytes: int | None = Field(default=None, gt=0)
    deployment_provider_enabled: bool = False
    deployment_target_id: str = "remote-workload"
    deployment_target_name: str = "Remote container workload"
    deployment_target_max_resources: int | None = Field(default=None, gt=0)
    deployment_target_max_cpu_millis: int | None = Field(default=None, gt=0)
    deployment_target_max_memory_bytes: int | None = Field(default=None, gt=0)
    opa_url: str
    github_api_url: str

    @field_validator("postgres_version")
    @classmethod
    def valid_postgres_version(cls, value: str) -> str:
        if not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3})?", value):
            raise ValueError("PostgreSQL version must be a major or major.minor version")
        return value

    @field_validator("docker_target_id")
    @classmethod
    def valid_docker_target_id(cls, value: str) -> str:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,99}", value):
            raise ValueError("Docker target identity is invalid")
        return value

    @field_validator("docker_target_name")
    @classmethod
    def valid_docker_target_name(cls, value: str) -> str:
        if not value.strip() or value != value.strip() or len(value) > 100:
            raise ValueError("Docker target name is invalid")
        return value

    @field_validator("build_target_id")
    @classmethod
    def valid_build_target_id(cls, value: str) -> str:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,99}", value):
            raise ValueError("Build target identity is invalid")
        return value

    @field_validator("build_target_name")
    @classmethod
    def valid_build_target_name(cls, value: str) -> str:
        if not value.strip() or value != value.strip() or len(value) > 100:
            raise ValueError("Build target name is invalid")
        return value

    @field_validator("deployment_target_id")
    @classmethod
    def valid_deployment_target_id(cls, value: str) -> str:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,99}", value):
            raise ValueError("Deployment target identity is invalid")
        return value

    @field_validator("deployment_target_name")
    @classmethod
    def valid_deployment_target_name(cls, value: str) -> str:
        if not value.strip() or value != value.strip() or len(value) > 100:
            raise ValueError("Deployment target name is invalid")
        return value

    @model_validator(mode="after")
    def github_app_configuration_is_complete(self) -> BackendSettings:
        if (self.github_app_id is None) != (self.github_app_private_key is None):
            raise ValueError("GitHub App ID and private key must be configured together")
        if self.github_app_id is not None and not re.fullmatch(r"[0-9]{1,20}", self.github_app_id):
            raise ValueError("GitHub App ID must be numeric")
        configured = (
            self.github_app_slug,
            self.github_client_id,
            self.github_client_secret,
            self.github_callback_url,
        )
        if any(value is not None for value in configured) and any(
            value is None for value in configured
        ):
            raise ValueError(
                "GitHub App slug, OAuth client credentials, and callback URL are required together"
            )
        if self.github_callback_url is not None and self.github_app_id is None:
            raise ValueError(
                "GitHub App ID and private key are required for interactive authorization"
            )
        if self.github_callback_url is not None:
            from urllib.parse import urlsplit

            callback = urlsplit(self.github_callback_url)
            local = callback.hostname in {"localhost", "127.0.0.1", "::1"}
            if (
                callback.scheme
                != ("http" if local and self.environment in {"local", "test"} else "https")
                or not callback.hostname
                or callback.fragment
            ):
                raise ValueError("GitHub callback must use HTTPS except on local development hosts")
        return self

    @model_validator(mode="after")
    def runtime_credential_configuration_is_complete(self) -> BackendSettings:
        if (self.customer_server_credential_key is None) != (
            self.customer_server_credential_key_id is None
        ):
            raise ValueError(
                "Customer server credential key and key ID must be configured together"
            )
        if self.customer_server_credential_key_id is not None and not re.fullmatch(
            r"[A-Za-z0-9._:-]{1,100}", self.customer_server_credential_key_id
        ):
            raise ValueError("Customer server credential key ID is invalid")
        if self.customer_server_execution_enabled and (
            self.customer_server_credential_key is None
            or self.customer_server_credential_key_id is None
        ):
            raise ValueError(
                "Enabled customer server execution requires the credential key and key ID"
            )
        if self.server_verification_execution_enabled and not (
            self.customer_server_execution_enabled
        ):
            raise ValueError(
                "Enabled server verification requires customer server execution credentials"
            )
        return self

    @model_validator(mode="after")
    def resource_catalog_configuration_is_valid(self) -> BackendSettings:
        if self.build_provider_enabled:
            if any(
                value is None
                for value in (
                    self.build_target_max_resources,
                    self.build_target_max_cpu_millis,
                    self.build_target_max_memory_bytes,
                    self.build_target_max_storage_bytes,
                )
            ):
                raise ValueError("Enabled image builds require explicit target capacity")
            assert self.build_target_max_resources is not None
            assert self.build_target_max_cpu_millis is not None
            assert self.build_target_max_memory_bytes is not None
            if self.build_target_id in {self.docker_target_id, self.deployment_target_id}:
                raise ValueError("Image build and database targets must be separate")
            if (
                self.build_target_max_resources > self.build_target_max_cpu_millis
                or self.build_target_max_resources > self.build_target_max_memory_bytes
            ):
                raise ValueError(
                    "Image build target CPU and memory must provide a positive share per slot"
                )

        if self.deployment_provider_enabled and any(
            value is None
            for value in (
                self.deployment_target_max_resources,
                self.deployment_target_max_cpu_millis,
                self.deployment_target_max_memory_bytes,
            )
        ):
            raise ValueError("Enabled deployments require explicit target capacity")

        if self.ec2_vm_provider_enabled:
            required_ec2 = (
                self.ec2_vm_image_id,
                self.ec2_vm_image_owner_id,
                self.ec2_vm_image_version,
                self.ec2_vm_instance_type,
                self.ec2_vm_root_volume_gib,
                self.ec2_vm_cpu_millis,
                self.ec2_vm_memory_bytes,
                self.ec2_vm_target_max_resources,
                self.ec2_vm_target_max_cpu_millis,
                self.ec2_vm_target_max_memory_bytes,
                self.ec2_vm_target_max_storage_bytes,
            )
            if any(value is None for value in required_ec2):
                raise ValueError("Enabled EC2 provisioning requires complete resource options")
            assert self.ec2_vm_root_volume_gib is not None
            assert self.ec2_vm_cpu_millis is not None
            assert self.ec2_vm_memory_bytes is not None
            assert self.ec2_vm_target_max_resources is not None
            assert self.ec2_vm_target_max_cpu_millis is not None
            assert self.ec2_vm_target_max_memory_bytes is not None
            assert self.ec2_vm_target_max_storage_bytes is not None
            if (
                not re.fullmatch(r"ami-[0-9a-f]{8,17}", self.ec2_vm_image_id or "")
                or not re.fullmatch(r"[0-9]{12}", self.ec2_vm_image_owner_id or "")
                or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,49}", self.ec2_vm_image_version or "")
                or not re.fullmatch(r"[a-z][0-9][a-z0-9.]{0,20}", self.ec2_vm_instance_type or "")
                or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,99}", self.ec2_vm_network_profile_id)
                or not 8 <= self.ec2_vm_root_volume_gib <= 1024
                or self.ec2_vm_target_id
                in {self.docker_target_id, self.build_target_id, self.deployment_target_id}
            ):
                raise ValueError("EC2 virtual machine target configuration is invalid")
            if (
                self.ec2_vm_cpu_millis * self.ec2_vm_target_max_resources
                > self.ec2_vm_target_max_cpu_millis
                or self.ec2_vm_memory_bytes * self.ec2_vm_target_max_resources
                > self.ec2_vm_target_max_memory_bytes
                or self.ec2_vm_root_volume_gib * 1024**3 * self.ec2_vm_target_max_resources
                > self.ec2_vm_target_max_storage_bytes
            ):
                raise ValueError("EC2 virtual machine target capacity is inconsistent")

        if self.rds_provider_enabled:
            required_rds = (
                self.rds_postgres_version,
                self.rds_instance_class,
                self.rds_storage_gib,
                self.rds_cpu_millis,
                self.rds_memory_bytes,
                self.rds_target_max_resources,
                self.rds_target_max_cpu_millis,
                self.rds_target_max_memory_bytes,
                self.rds_target_max_storage_bytes,
            )
            if self.platform_installation_id is None or self.resource_key is None:
                raise ValueError(
                    "Enabled AWS RDS provisioning requires platform identity and "
                    "encrypted credential storage"
                )
            if any(value is None for value in required_rds):
                raise ValueError("Enabled AWS RDS provisioning requires complete resource options")
            assert self.rds_storage_gib is not None
            assert self.rds_cpu_millis is not None
            assert self.rds_memory_bytes is not None
            assert self.rds_target_max_resources is not None
            assert self.rds_target_max_cpu_millis is not None
            assert self.rds_target_max_memory_bytes is not None
            assert self.rds_target_max_storage_bytes is not None
            if (
                not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3})?", self.rds_postgres_version or "")
                or not re.fullmatch(r"db\.[a-z0-9.]+", self.rds_instance_class or "")
                or self.rds_target_id in {self.docker_target_id, self.build_target_id}
                or (
                    self.deployment_provider_enabled
                    and self.rds_target_id == self.deployment_target_id
                )
                or (self.ec2_vm_provider_enabled and self.rds_target_id == self.ec2_vm_target_id)
            ):
                raise ValueError("AWS RDS PostgreSQL target configuration is invalid")
            if (
                self.rds_cpu_millis * self.rds_target_max_resources > self.rds_target_max_cpu_millis
                or self.rds_memory_bytes * self.rds_target_max_resources
                > self.rds_target_max_memory_bytes
                or self.rds_storage_gib * 1024**3 * self.rds_target_max_resources
                > self.rds_target_max_storage_bytes
            ):
                raise ValueError("AWS RDS target capacity is inconsistent")
        return self
