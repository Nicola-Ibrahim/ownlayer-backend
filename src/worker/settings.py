"""Redis Streams and TaskIQ runtime settings."""

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from backend_settings import BackendSettings
from hub.infra.delivery.registry_auth import is_aws_ecr_registry


class WorkerBackendSettings(BackendSettings):
    """Worker configuration without the API-only token pepper secret."""

    token_pepper: SecretStr | None = None  # type: ignore[assignment]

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
