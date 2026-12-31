"""Configuration consumed by Worker processes and their external providers."""

import os
import re
from enum import StrEnum
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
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


class WorkerDatabaseSettings(BaseSettings):
    """Independent Worker database connection and pool configuration."""

    model_config = SettingsConfigDict(
        env_prefix="",
        env_ignore_empty=True,
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
        frozen=True,
        populate_by_name=True,
    )

    database_url: SecretStr = Field(
        repr=False,
        validation_alias=AliasChoices("WORKER_DATABASE_URL", "DATABASE_URL", "database_url"),
    )
    database_connect_timeout: int = Field(
        default=3,
        ge=1,
        le=30,
        validation_alias=AliasChoices(
            "WORKER_DATABASE_CONNECT_TIMEOUT",
            "DATABASE_CONNECT_TIMEOUT",
            "database_connect_timeout",
        ),
    )
    database_pool_size: int = Field(
        default=5,
        ge=1,
        le=100,
        validation_alias=AliasChoices(
            "WORKER_DATABASE_POOL_SIZE", "DATABASE_POOL_SIZE", "database_pool_size"
        ),
    )
    database_max_overflow: int = Field(
        default=5,
        ge=0,
        le=100,
        validation_alias=AliasChoices(
            "WORKER_DATABASE_MAX_OVERFLOW", "DATABASE_MAX_OVERFLOW", "database_max_overflow"
        ),
    )
    database_pool_timeout: int = Field(
        default=30,
        ge=1,
        le=300,
        validation_alias=AliasChoices(
            "WORKER_DATABASE_POOL_TIMEOUT", "DATABASE_POOL_TIMEOUT", "database_pool_timeout"
        ),
    )
    database_pool_recycle_seconds: int = Field(
        default=1800,
        ge=-1,
        le=86400,
        validation_alias=AliasChoices(
            "WORKER_DATABASE_POOL_RECYCLE_SECONDS",
            "DATABASE_POOL_RECYCLE_SECONDS",
            "database_pool_recycle_seconds",
        ),
    )

    @field_validator("database_url")
    @classmethod
    def require_postgres_driver(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith("postgresql+psycopg://"):
            raise ValueError("Worker database URL must use postgresql+psycopg")
        return value


class WorkerSettings(BaseSettings):
    """Provider execution configuration; aliases retain deployed BACKEND_* names."""

    model_config = SettingsConfigDict(
        env_prefix="WORKER_",
        env_ignore_empty=True,
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
        frozen=True,
        populate_by_name=True,
    )

    environment: str = Field(
        default="dev",
        validation_alias=AliasChoices("WORKER_ENVIRONMENT", "BACKEND_ENVIRONMENT", "environment"),
    )
    installation_id: UUID | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "WORKER_INSTALLATION_ID", "BACKEND_INSTALLATION_ID", "installation_id"
        ),
    )

    server_verification_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "WORKER_SERVER_VERIFICATION_ENABLED", "server_verification_enabled"
        ),
    )
    customer_server_execution_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "WORKER_CUSTOMER_SERVER_EXECUTION_ENABLED",
            "BACKEND_CUSTOMER_SERVER_EXECUTION_ENABLED",
            "customer_server_execution_enabled",
        ),
    )
    terraform_execution_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "WORKER_TERRAFORM_EXECUTION_ENABLED",
            "BACKEND_TERRAFORM_EXECUTION_ENABLED",
            "terraform_execution_enabled",
        ),
    )
    source_control_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "WORKER_SOURCE_CONTROL_EXECUTION_ENABLED",
            "BACKEND_SOURCE_CONTROL_EXECUTION_ENABLED",
            "source_control_enabled",
        ),
    )
    hosting_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "WORKER_HOSTING_EXECUTION_ENABLED",
            "BACKEND_HOSTING_EXECUTION_ENABLED",
            "hosting_enabled",
        ),
    )
    delivery_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "WORKER_DELIVERY_EXECUTION_ENABLED",
            "BACKEND_DELIVERY_EXECUTION_ENABLED",
            "delivery_enabled",
        ),
    )
    local_provider_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "WORKER_LOCAL_PROVIDER_ENABLED",
            "BACKEND_LOCAL_PROVIDER_ENABLED",
            "local_provider_enabled",
        ),
    )
    rds_provider_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "WORKER_RDS_PROVIDER_ENABLED", "BACKEND_RDS_PROVIDER_ENABLED", "rds_provider_enabled"
        ),
    )
    ec2_vm_provider_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "WORKER_EC2_VM_PROVIDER_ENABLED",
            "BACKEND_EC2_VM_PROVIDER_ENABLED",
            "ec2_vm_provider_enabled",
        ),
    )
    build_provider_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "WORKER_BUILD_PROVIDER_ENABLED",
            "BACKEND_BUILD_PROVIDER_ENABLED",
            "build_provider_enabled",
        ),
    )
    deployment_provider_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "WORKER_DEPLOYMENT_PROVIDER_ENABLED",
            "BACKEND_DEPLOYMENT_PROVIDER_ENABLED",
            "deployment_provider_enabled",
        ),
    )

    backend_context_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "WORKER_SERVER_VERIFICATION_BACKEND_CONTEXT_URL", "backend_context_url"
        ),
    )
    backend_context_token: SecretStr | None = Field(
        default=None,
        repr=False,
        min_length=32,
        validation_alias=AliasChoices(
            "BACKEND_WORKER_EXECUTION_TOKEN",
            "WORKER_SERVER_VERIFICATION_BACKEND_CONTEXT_TOKEN",
            "backend_context_token",
        ),
    )

    terraform_binary_path: Path = Field(
        default=Path("/usr/local/bin/terraform"),
        validation_alias=AliasChoices(
            "WORKER_TERRAFORM_BINARY_PATH", "BACKEND_TERRAFORM_BINARY_PATH", "terraform_binary_path"
        ),
    )
    terraform_blueprint_path: Path = Field(
        default=Path(__file__).parent / "templates/terraform/aws-customer-vps/1.0.0",
        validation_alias=AliasChoices(
            "WORKER_TERRAFORM_BLUEPRINT_PATH",
            "BACKEND_TERRAFORM_BLUEPRINT_PATH",
            "terraform_blueprint_path",
        ),
    )
    customer_vps_playbook_path: Path = Field(
        default=Path(__file__).parent / "templates/ansible/customer-vps/1.0.0/configure_docker.yml",
        validation_alias=AliasChoices(
            "WORKER_CUSTOMER_VPS_PLAYBOOK_PATH",
            "BACKEND_CUSTOMER_VPS_PLAYBOOK_PATH",
            "customer_vps_playbook_path",
        ),
    )
    build_execution_timeout_seconds: int = Field(
        default=1800,
        ge=1,
        le=14400,
        validation_alias=AliasChoices(
            "WORKER_BUILD_EXECUTION_TIMEOUT_SECONDS",
            "BACKEND_BUILD_EXECUTION_TIMEOUT_SECONDS",
            "build_execution_timeout_seconds",
        ),
    )

    docker_url: str = Field(
        default="unix:///var/run/docker.sock",
        validation_alias=AliasChoices("WORKER_DOCKER_URL", "BACKEND_DOCKER_URL", "docker_url"),
    )
    docker_target_id: str = Field(
        default="local",
        validation_alias=AliasChoices(
            "WORKER_DOCKER_TARGET_ID", "BACKEND_DOCKER_TARGET_ID", "docker_target_id"
        ),
    )
    docker_bind_host: str = Field(
        default="127.0.0.1",
        validation_alias=AliasChoices(
            "WORKER_DOCKER_BIND_HOST", "BACKEND_DOCKER_BIND_HOST", "docker_bind_host"
        ),
    )
    docker_tls_ca_pem: SecretStr | None = Field(
        default=None,
        repr=False,
        validation_alias=AliasChoices(
            "WORKER_DOCKER_TLS_CA_PEM", "BACKEND_DOCKER_TLS_CA_PEM", "docker_tls_ca_pem"
        ),
    )
    docker_tls_certificate_pem: SecretStr | None = Field(
        default=None,
        repr=False,
        validation_alias=AliasChoices(
            "WORKER_DOCKER_TLS_CERTIFICATE_PEM",
            "BACKEND_DOCKER_TLS_CERTIFICATE_PEM",
            "docker_tls_certificate_pem",
        ),
    )
    docker_tls_private_key_pem: SecretStr | None = Field(
        default=None,
        repr=False,
        validation_alias=AliasChoices(
            "WORKER_DOCKER_TLS_PRIVATE_KEY_PEM",
            "BACKEND_DOCKER_TLS_PRIVATE_KEY_PEM",
            "docker_tls_private_key_pem",
        ),
    )
    postgres_image: str = Field(
        default="postgres:16",
        validation_alias=AliasChoices(
            "WORKER_POSTGRES_IMAGE", "BACKEND_POSTGRES_IMAGE", "postgres_image"
        ),
    )
    postgres_version: str = Field(
        default="16",
        validation_alias=AliasChoices(
            "WORKER_POSTGRES_VERSION", "BACKEND_POSTGRES_VERSION", "postgres_version"
        ),
    )
    advertised_host: str = Field(
        default="127.0.0.1",
        validation_alias=AliasChoices(
            "WORKER_ADVERTISED_HOST", "BACKEND_ADVERTISED_HOST", "advertised_host"
        ),
    )

    rds_region: str | None = Field(
        default=None,
        validation_alias=AliasChoices("WORKER_RDS_REGION", "BACKEND_RDS_REGION", "rds_region"),
    )
    rds_target_id: str = Field(
        default="aws-rds",
        validation_alias=AliasChoices(
            "WORKER_RDS_TARGET_ID", "BACKEND_RDS_TARGET_ID", "rds_target_id"
        ),
    )
    rds_postgres_version: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "WORKER_RDS_POSTGRES_VERSION", "BACKEND_RDS_POSTGRES_VERSION", "rds_postgres_version"
        ),
    )
    rds_instance_class: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "WORKER_RDS_INSTANCE_CLASS", "BACKEND_RDS_INSTANCE_CLASS", "rds_instance_class"
        ),
    )
    rds_storage_gib: int | None = Field(
        default=None,
        ge=20,
        validation_alias=AliasChoices(
            "WORKER_RDS_STORAGE_GIB", "BACKEND_RDS_STORAGE_GIB", "rds_storage_gib"
        ),
    )
    rds_subnet_group: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "WORKER_RDS_SUBNET_GROUP", "BACKEND_RDS_SUBNET_GROUP", "rds_subnet_group"
        ),
    )
    rds_security_group_ids: tuple[str, ...] = Field(
        default=(),
        validation_alias=AliasChoices(
            "WORKER_RDS_SECURITY_GROUP_IDS",
            "BACKEND_RDS_SECURITY_GROUP_IDS",
            "rds_security_group_ids",
        ),
    )
    rds_ca_certificate_pem: SecretStr | None = Field(
        default=None,
        repr=False,
        validation_alias=AliasChoices(
            "WORKER_RDS_CA_CERTIFICATE_PEM",
            "BACKEND_RDS_CA_CERTIFICATE_PEM",
            "rds_ca_certificate_pem",
        ),
    )
    ec2_vm_region: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "WORKER_EC2_VM_REGION", "BACKEND_EC2_VM_REGION", "ec2_vm_region"
        ),
    )
    ec2_vm_target_id: str = Field(
        default="aws-ec2",
        validation_alias=AliasChoices(
            "WORKER_EC2_VM_TARGET_ID", "BACKEND_EC2_VM_TARGET_ID", "ec2_vm_target_id"
        ),
    )
    ec2_vm_image_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "WORKER_EC2_VM_IMAGE_ID", "BACKEND_EC2_VM_IMAGE_ID", "ec2_vm_image_id"
        ),
    )
    ec2_vm_image_owner_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "WORKER_EC2_VM_IMAGE_OWNER_ID", "BACKEND_EC2_VM_IMAGE_OWNER_ID", "ec2_vm_image_owner_id"
        ),
    )
    ec2_vm_image_version: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "WORKER_EC2_VM_IMAGE_VERSION", "BACKEND_EC2_VM_IMAGE_VERSION", "ec2_vm_image_version"
        ),
    )
    ec2_vm_instance_type: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "WORKER_EC2_VM_INSTANCE_TYPE", "BACKEND_EC2_VM_INSTANCE_TYPE", "ec2_vm_instance_type"
        ),
    )
    ec2_vm_subnet_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "WORKER_EC2_VM_SUBNET_ID", "BACKEND_EC2_VM_SUBNET_ID", "ec2_vm_subnet_id"
        ),
    )
    ec2_vm_security_group_ids: tuple[str, ...] = Field(
        default=(),
        validation_alias=AliasChoices(
            "WORKER_EC2_VM_SECURITY_GROUP_IDS",
            "BACKEND_EC2_VM_SECURITY_GROUP_IDS",
            "ec2_vm_security_group_ids",
        ),
    )
    ec2_vm_allowed_peer_security_group_ids: tuple[str, ...] = Field(
        default=(),
        validation_alias=AliasChoices(
            "WORKER_EC2_VM_ALLOWED_PEER_SECURITY_GROUP_IDS",
            "BACKEND_EC2_VM_ALLOWED_PEER_SECURITY_GROUP_IDS",
            "ec2_vm_allowed_peer_security_group_ids",
        ),
    )
    ec2_vm_network_profile_id: str = Field(
        default="private",
        validation_alias=AliasChoices(
            "WORKER_EC2_VM_NETWORK_PROFILE_ID",
            "BACKEND_EC2_VM_NETWORK_PROFILE_ID",
            "ec2_vm_network_profile_id",
        ),
    )
    ec2_vm_instance_profile_arn: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "WORKER_EC2_VM_INSTANCE_PROFILE_ARN",
            "BACKEND_EC2_VM_INSTANCE_PROFILE_ARN",
            "ec2_vm_instance_profile_arn",
        ),
    )
    ec2_vm_root_device_name: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "WORKER_EC2_VM_ROOT_DEVICE_NAME",
            "BACKEND_EC2_VM_ROOT_DEVICE_NAME",
            "ec2_vm_root_device_name",
        ),
    )
    ec2_vm_root_volume_gib: int | None = Field(
        default=None,
        gt=0,
        validation_alias=AliasChoices(
            "WORKER_EC2_VM_ROOT_VOLUME_GIB",
            "BACKEND_EC2_VM_ROOT_VOLUME_GIB",
            "ec2_vm_root_volume_gib",
        ),
    )

    build_docker_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "WORKER_BUILD_DOCKER_URL", "BACKEND_BUILD_DOCKER_URL", "build_docker_url"
        ),
    )
    build_tls_ca_pem: SecretStr | None = Field(
        default=None,
        repr=False,
        validation_alias=AliasChoices(
            "WORKER_BUILD_TLS_CA_PEM", "BACKEND_BUILD_TLS_CA_PEM", "build_tls_ca_pem"
        ),
    )
    build_tls_certificate_pem: SecretStr | None = Field(
        default=None,
        repr=False,
        validation_alias=AliasChoices(
            "WORKER_BUILD_TLS_CERTIFICATE_PEM",
            "BACKEND_BUILD_TLS_CERTIFICATE_PEM",
            "build_tls_certificate_pem",
        ),
    )
    build_tls_private_key_pem: SecretStr | None = Field(
        default=None,
        repr=False,
        validation_alias=AliasChoices(
            "WORKER_BUILD_TLS_PRIVATE_KEY_PEM",
            "BACKEND_BUILD_TLS_PRIVATE_KEY_PEM",
            "build_tls_private_key_pem",
        ),
    )
    build_registry: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "WORKER_BUILD_REGISTRY", "BACKEND_BUILD_REGISTRY", "build_registry"
        ),
    )
    build_registry_username: SecretStr | None = Field(
        default=None,
        repr=False,
        validation_alias=AliasChoices(
            "WORKER_BUILD_REGISTRY_USERNAME",
            "BACKEND_BUILD_REGISTRY_USERNAME",
            "build_registry_username",
        ),
    )
    build_registry_password: SecretStr | None = Field(
        default=None,
        repr=False,
        validation_alias=AliasChoices(
            "WORKER_BUILD_REGISTRY_PASSWORD",
            "BACKEND_BUILD_REGISTRY_PASSWORD",
            "build_registry_password",
        ),
    )
    build_target_max_resources: int | None = Field(
        default=None,
        gt=0,
        validation_alias=AliasChoices(
            "WORKER_BUILD_TARGET_MAX_RESOURCES",
            "BACKEND_BUILD_TARGET_MAX_RESOURCES",
            "build_target_max_resources",
        ),
    )
    build_target_max_cpu_millis: int | None = Field(
        default=None,
        gt=0,
        validation_alias=AliasChoices(
            "WORKER_BUILD_TARGET_MAX_CPU_MILLIS",
            "BACKEND_BUILD_TARGET_MAX_CPU_MILLIS",
            "build_target_max_cpu_millis",
        ),
    )
    build_target_max_memory_bytes: int | None = Field(
        default=None,
        gt=0,
        validation_alias=AliasChoices(
            "WORKER_BUILD_TARGET_MAX_MEMORY_BYTES",
            "BACKEND_BUILD_TARGET_MAX_MEMORY_BYTES",
            "build_target_max_memory_bytes",
        ),
    )

    deployment_target_id: str = Field(
        default="remote-workload",
        validation_alias=AliasChoices(
            "WORKER_DEPLOYMENT_TARGET_ID", "BACKEND_DEPLOYMENT_TARGET_ID", "deployment_target_id"
        ),
    )
    deployment_container_runtime: Literal["runsc", "kata"] | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "WORKER_DEPLOYMENT_CONTAINER_RUNTIME",
            "BACKEND_DEPLOYMENT_CONTAINER_RUNTIME",
            "deployment_container_runtime",
        ),
    )
    deployment_docker_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "WORKER_DEPLOYMENT_DOCKER_URL", "BACKEND_DEPLOYMENT_DOCKER_URL", "deployment_docker_url"
        ),
    )
    deployment_tls_ca_pem: SecretStr | None = Field(
        default=None,
        repr=False,
        validation_alias=AliasChoices(
            "WORKER_DEPLOYMENT_TLS_CA_PEM", "BACKEND_DEPLOYMENT_TLS_CA_PEM", "deployment_tls_ca_pem"
        ),
    )
    deployment_tls_certificate_pem: SecretStr | None = Field(
        default=None,
        repr=False,
        validation_alias=AliasChoices(
            "WORKER_DEPLOYMENT_TLS_CERTIFICATE_PEM",
            "BACKEND_DEPLOYMENT_TLS_CERTIFICATE_PEM",
            "deployment_tls_certificate_pem",
        ),
    )
    deployment_tls_private_key_pem: SecretStr | None = Field(
        default=None,
        repr=False,
        validation_alias=AliasChoices(
            "WORKER_DEPLOYMENT_TLS_PRIVATE_KEY_PEM",
            "BACKEND_DEPLOYMENT_TLS_PRIVATE_KEY_PEM",
            "deployment_tls_private_key_pem",
        ),
    )
    deployment_registry: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "WORKER_DEPLOYMENT_REGISTRY", "BACKEND_DEPLOYMENT_REGISTRY", "deployment_registry"
        ),
    )
    deployment_registry_username: SecretStr | None = Field(
        default=None,
        repr=False,
        validation_alias=AliasChoices(
            "WORKER_DEPLOYMENT_REGISTRY_USERNAME",
            "BACKEND_DEPLOYMENT_REGISTRY_USERNAME",
            "deployment_registry_username",
        ),
    )
    deployment_registry_password: SecretStr | None = Field(
        default=None,
        repr=False,
        validation_alias=AliasChoices(
            "WORKER_DEPLOYMENT_REGISTRY_PASSWORD",
            "BACKEND_DEPLOYMENT_REGISTRY_PASSWORD",
            "deployment_registry_password",
        ),
    )
    deployment_ingress_domain: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "WORKER_DEPLOYMENT_INGRESS_DOMAIN",
            "BACKEND_DEPLOYMENT_INGRESS_DOMAIN",
            "deployment_ingress_domain",
        ),
    )
    deployment_ingress_container: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "WORKER_DEPLOYMENT_INGRESS_CONTAINER",
            "BACKEND_DEPLOYMENT_INGRESS_CONTAINER",
            "deployment_ingress_container",
        ),
    )
    deployment_routing_key: SecretStr | None = Field(
        default=None,
        min_length=32,
        repr=False,
        validation_alias=AliasChoices(
            "WORKER_DEPLOYMENT_ROUTING_KEY",
            "BACKEND_DEPLOYMENT_ROUTING_KEY",
            "deployment_routing_key",
        ),
    )
    deployment_target_max_cpu_millis: int | None = Field(
        default=None,
        gt=0,
        validation_alias=AliasChoices(
            "WORKER_DEPLOYMENT_TARGET_MAX_CPU_MILLIS",
            "BACKEND_DEPLOYMENT_TARGET_MAX_CPU_MILLIS",
            "deployment_target_max_cpu_millis",
        ),
    )
    deployment_target_max_memory_bytes: int | None = Field(
        default=None,
        gt=0,
        validation_alias=AliasChoices(
            "WORKER_DEPLOYMENT_TARGET_MAX_MEMORY_BYTES",
            "BACKEND_DEPLOYMENT_TARGET_MAX_MEMORY_BYTES",
            "deployment_target_max_memory_bytes",
        ),
    )
    github_api_url: str = Field(
        default="https://api.github.com",
        validation_alias=AliasChoices(
            "WORKER_GITHUB_API_URL", "BACKEND_GITHUB_API_URL", "github_api_url"
        ),
    )
    github_app_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "WORKER_GITHUB_APP_ID", "BACKEND_GITHUB_APP_ID", "github_app_id"
        ),
    )
    github_app_private_key: SecretStr | None = Field(
        default=None,
        repr=False,
        validation_alias=AliasChoices(
            "WORKER_GITHUB_APP_PRIVATE_KEY",
            "BACKEND_GITHUB_APP_PRIVATE_KEY",
            "github_app_private_key",
        ),
    )

    @field_validator("docker_url")
    @classmethod
    def trusted_docker_transport(cls, value: str) -> str:
        if not value.startswith(("unix://", "https://")):
            raise ValueError("Docker must use a Unix socket or verified HTTPS transport")
        return value

    @field_validator("postgres_version")
    @classmethod
    def valid_postgres_version(cls, value: str) -> str:
        if re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3})?", value) is None:
            raise ValueError("PostgreSQL version must be a major or major.minor version")
        return value

    @model_validator(mode="after")
    def valid_runtime_configuration(self) -> WorkerSettings:
        if self.server_verification_enabled and not self.customer_server_execution_enabled:
            raise ValueError("Enabled server verification requires customer server execution")
        if self.backend_context_url is not None and not self.backend_context_url.startswith(
            ("https://", "http://")
        ):
            raise ValueError("Backend execution context URL must use HTTP or HTTPS")
        if (
            self.backend_context_url is not None
            and self.environment not in {"dev", "local", "test"}
            and not self.backend_context_url.startswith("https://")
        ):
            raise ValueError("Non-development execution context must use HTTPS")
        if self.terraform_execution_enabled and (
            not self.terraform_binary_path.is_file()
            or not os.access(self.terraform_binary_path, os.X_OK)
            or not self.terraform_blueprint_path.is_dir()
            or not (self.terraform_blueprint_path / "main.tf").is_file()
            or not (self.terraform_blueprint_path / ".terraform.lock.hcl").is_file()
        ):
            raise ValueError("Enabled customer Terraform execution requires the pinned runtime")
        if self.rds_provider_enabled and self.rds_ca_certificate_pem is None:
            raise ValueError("Enabled AWS RDS provisioning requires the worker-only RDS CA bundle")
        if self.rds_ca_certificate_pem is not None and not all(
            marker in self.rds_ca_certificate_pem.get_secret_value()
            for marker in ("-----BEGIN CERTIFICATE-----", "-----END CERTIFICATE-----")
        ):
            raise ValueError("AWS RDS CA certificate is invalid")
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
        if self.deployment_provider_enabled and self.deployment_docker_url == self.docker_url:
            if self.deployment_target_id != self.docker_target_id:
                raise ValueError(
                    "Shared database and workload Docker endpoints require matching target IDs"
                )
            if (
                self.deployment_tls_ca_pem != self.docker_tls_ca_pem
                or self.deployment_tls_certificate_pem != self.docker_tls_certificate_pem
                or self.deployment_tls_private_key_pem != self.docker_tls_private_key_pem
            ):
                raise ValueError(
                    "Shared Docker targets require the same Docker Engine and TLS identity"
                )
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
        if self.docker_url.startswith("https://") and any(
            value is None
            for value in (
                self.docker_tls_ca_pem,
                self.docker_tls_certificate_pem,
                self.docker_tls_private_key_pem,
            )
        ):
            raise ValueError("HTTPS Docker access requires complete mutual TLS material")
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
