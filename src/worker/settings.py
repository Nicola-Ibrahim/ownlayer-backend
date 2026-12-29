"""Redis Streams and TaskIQ runtime settings."""

import os
from enum import StrEnum
from pathlib import Path
from typing import Any, cast

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from backend_settings import BackendSettings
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


class InfrastructureWorkerSettings(BaseSettings):
    """Credentials and execution paths used only by the provisioning worker role."""

    model_config = SettingsConfigDict(
        env_prefix="BACKEND_",
        env_ignore_empty=True,
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
        frozen=True,
    )

    customer_server_credential_key: SecretStr | None = Field(default=None, repr=False)
    customer_server_credential_key_id: str | None = Field(
        default=None, min_length=1, max_length=100
    )
    customer_server_execution_enabled: bool = False
    terraform_execution_enabled: bool = False
    terraform_binary_path: Path = Path("/usr/local/bin/terraform")
    terraform_blueprint_path: Path = Path("/app/worker/templates/terraform/aws-customer-vps/1.0.0")
    customer_vps_playbook_path: Path = Path(
        "/app/worker/templates/ansible/customer-vps/1.0.0/configure_docker.yml"
    )

    @model_validator(mode="after")
    def valid_configuration(self) -> "InfrastructureWorkerSettings":
        if (self.customer_server_credential_key is None) != (
            self.customer_server_credential_key_id is None
        ):
            raise ValueError(
                "Customer server credential key and key ID must be configured together"
            )
        key_id = self.customer_server_credential_key_id
        if key_id is not None and not all(char.isalnum() or char in "._:-" for char in key_id):
            raise ValueError("Customer server credential key ID is invalid")
        if self.customer_server_execution_enabled and (
            self.customer_server_credential_key is None or key_id is None
        ):
            raise ValueError(
                "Enabled customer server execution requires the credential key and key ID"
            )
        if self.terraform_execution_enabled and (
            not self.terraform_binary_path.is_file()
            or not os.access(self.terraform_binary_path, os.X_OK)
            or not self.terraform_blueprint_path.is_dir()
            or not (self.terraform_blueprint_path / "main.tf").is_file()
            or not (self.terraform_blueprint_path / ".terraform.lock.hcl").is_file()
        ):
            raise ValueError("Enabled customer Terraform execution requires the pinned runtime")
        return self


class ServerVerificationWorkerSettings(BaseSettings):
    """Independent Worker database and authenticated Backend context client settings."""

    model_config = SettingsConfigDict(
        env_prefix="WORKER_SERVER_VERIFICATION_",
        env_ignore_empty=True,
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
        frozen=True,
    )

    enabled: bool = False
    environment: str = "dev"
    database_url: SecretStr | None = Field(
        default=None,
        repr=False,
        validation_alias=AliasChoices("WORKER_DATABASE_URL", "database_url"),
    )
    backend_context_url: str | None = None
    backend_context_token: SecretStr | None = Field(default=None, repr=False, min_length=32)

    @model_validator(mode="after")
    def valid_settings(self) -> "ServerVerificationWorkerSettings":
        if self.enabled and (
            self.database_url is None
            or self.backend_context_url is None
            or self.backend_context_token is None
        ):
            raise ValueError(
                "Enabled server verification requires its Worker database and Backend "
                "context credentials"
            )
        if self.backend_context_url is not None and not self.backend_context_url.startswith(
            ("https://", "http://")
        ):
            raise ValueError("Backend execution context URL must use HTTP or HTTPS")
        if (
            self.backend_context_url is not None
            and self.environment not in {"dev", "local", "test"}
            and not self.backend_context_url.startswith("https://")
        ):
            raise ValueError("Non-development server verification context must use HTTPS")
        return self


class WorkerDatabaseSettings(BaseSettings):
    """Minimal settings for Worker-owned database-only processes such as the result relay."""

    model_config = SettingsConfigDict(
        env_prefix="",
        env_ignore_empty=True,
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
        frozen=True,
    )

    database_url: SecretStr = Field(validation_alias="WORKER_DATABASE_URL", repr=False)

    @field_validator("database_url")
    @classmethod
    def require_postgres_driver(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith("postgresql+psycopg://"):
            raise ValueError("Worker database URL must use postgresql+psycopg")
        return value


class WorkerBackendSettings(BackendSettings):
    """Worker configuration without the API-only token pepper secret."""

    token_pepper: SecretStr | None = None  # type: ignore[assignment]
    github_app_slug: str | None = Field(
        default=None, exclude=True, validation_alias="WORKER_UNUSED_GITHUB_APP_SLUG"
    )
    github_client_id: str | None = Field(
        default=None, exclude=True, validation_alias="WORKER_UNUSED_GITHUB_CLIENT_ID"
    )
    github_client_secret: SecretStr | None = Field(
        default=None, exclude=True, validation_alias="WORKER_UNUSED_GITHUB_CLIENT_SECRET"
    )
    github_callback_url: str | None = Field(
        default=None, exclude=True, validation_alias="WORKER_UNUSED_GITHUB_CALLBACK_URL"
    )
    github_webhook_secret: SecretStr | None = Field(
        default=None, exclude=True, validation_alias="WORKER_UNUSED_GITHUB_WEBHOOK_SECRET"
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        class FilterInteractiveGitHubSettings:
            def __init__(self, source: PydanticBaseSettingsSource) -> None:
                self._source = source

            def __call__(self) -> dict[str, Any]:
                values = self._source()
                for name in (
                    "github_app_slug",
                    "github_client_id",
                    "github_client_secret",
                    "github_callback_url",
                    "github_webhook_secret",
                    "WORKER_UNUSED_GITHUB_APP_SLUG",
                    "WORKER_UNUSED_GITHUB_CLIENT_ID",
                    "WORKER_UNUSED_GITHUB_CLIENT_SECRET",
                    "WORKER_UNUSED_GITHUB_CALLBACK_URL",
                    "WORKER_UNUSED_GITHUB_WEBHOOK_SECRET",
                ):
                    values.pop(name, None)
                return values

        filtered_env = FilterInteractiveGitHubSettings(env_settings)
        filtered_dotenv = FilterInteractiveGitHubSettings(dotenv_settings)
        return (
            init_settings,
            cast(PydanticBaseSettingsSource, filtered_env),
            cast(PydanticBaseSettingsSource, filtered_dotenv),
            file_secret_settings,
        )

    @model_validator(mode="after")
    def require_worker_docker_credentials(self) -> "WorkerBackendSettings":
        if self.rds_provider_enabled and self.rds_ca_certificate_pem is None:
            raise ValueError("Enabled AWS RDS provisioning requires the worker-only RDS CA bundle")
        if self.docker_url.startswith("https://") and any(
            value is None
            for value in (
                self.docker_tls_ca_pem,
                self.docker_tls_certificate_pem,
                self.docker_tls_private_key_pem,
            )
        ):
            raise ValueError("The resource worker requires complete Docker mutual TLS material")
        if self.build_provider_enabled and any(
            value is None
            for value in (
                self.build_tls_ca_pem,
                self.build_tls_certificate_pem,
                self.build_tls_private_key_pem,
            )
        ):
            raise ValueError("Enabled image builds require worker-only Docker TLS material")
        if (
            self.build_provider_enabled
            and not is_aws_ecr_registry(self.build_registry or "")
            and (self.build_registry_username is None or self.build_registry_password is None)
        ):
            raise ValueError("Non-ECR image builds require worker-only registry credentials")
        if (
            self.build_provider_enabled
            and is_aws_ecr_registry(self.build_registry or "")
            and (
                self.build_registry_username is not None or self.build_registry_password is not None
            )
        ):
            raise ValueError("AWS ECR authentication must use the worker AWS identity")
        if self.deployment_provider_enabled:
            if any(
                value is None
                for value in (
                    self.deployment_docker_url,
                    self.deployment_tls_ca_pem,
                    self.deployment_tls_certificate_pem,
                    self.deployment_tls_private_key_pem,
                    self.deployment_ingress_container,
                    self.deployment_routing_key,
                    self.deployment_container_runtime,
                )
            ):
                raise ValueError(
                    "Enabled deployments require worker-only mutual TLS, registry pull "
                    "configuration, ingress container, and routing key"
                )
            if not is_aws_ecr_registry(self.deployment_registry or "") and (
                self.deployment_registry_username is None
                or self.deployment_registry_password is None
            ):
                raise ValueError("Non-ECR deployments require worker-only registry credentials")
            if is_aws_ecr_registry(self.deployment_registry or "") and (
                self.deployment_registry_username is not None
                or self.deployment_registry_password is not None
            ):
                raise ValueError("AWS ECR authentication must use the worker AWS identity")
            workload_endpoint = self.deployment_docker_url
            if workload_endpoint == self.docker_url and (
                self.deployment_target_id != self.docker_target_id
            ):
                raise ValueError(
                    "Shared database and workload Docker endpoints require matching target IDs"
                )
            if workload_endpoint == self.build_docker_url:
                raise ValueError("Image build and deployment Docker endpoints must differ")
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

    redis_url: SecretStr
    queue_name: str = Field(min_length=1, max_length=128)
    consumer_group: str = Field(min_length=1, max_length=128)
    result_queue_name: str = Field(
        default="server-verification-results", min_length=1, max_length=128
    )
    result_consumer_group: str = Field(
        default="backend-server-verification-results", min_length=1, max_length=128
    )
    max_connections: int = Field(ge=2, le=500)
    stream_max_length: int = Field(ge=1_000, le=10_000_000)
    idle_timeout_ms: int = Field(ge=1_000, le=86_400_000)
    reclaim_lock_timeout_seconds: float = Field(gt=0, le=300)
    outbox_batch_size: int = Field(default=100, ge=1, le=1000)
    outbox_lease_seconds: int = Field(default=60, ge=1, le=3600)
    outbox_retry_delay_seconds: int = Field(default=5, ge=1, le=3600)
    outbox_poll_interval_seconds: float = Field(default=1, gt=0, le=60)
    recovery_rearm_seconds: int = Field(default=300, ge=30, le=86_400)
    retry_count: int = Field(default=5, ge=1, le=20)
    retry_delay_seconds: int = Field(default=5, ge=1, le=3600)
    retry_max_delay_seconds: int = Field(default=120, ge=1, le=86_400)
