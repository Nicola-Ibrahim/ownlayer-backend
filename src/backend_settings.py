"""Runtime configuration for backend services and workers."""

import re
from typing import ClassVar, Literal
from uuid import UUID

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class BackendSettings(BaseSettings):
    worker_runtime: ClassVar[bool] = False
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
    installation_id: UUID | None = None
    resource_key: SecretStr | None = None
    resource_key_id: str
    customer_server_credential_key: SecretStr | None = None
    customer_server_credential_key_id: str | None = None
    customer_server_execution_enabled: bool = False
    server_verification_execution_enabled: bool = False
    aws_connection_access_key_id: SecretStr | None = None
    aws_connection_secret_access_key: SecretStr | None = None
    aws_connection_session_token: SecretStr | None = None
    terraform_execution_enabled: bool = False
    github_app_id: str | None = None
    github_app_private_key: SecretStr | None = None
    github_app_slug: str | None = None
    github_client_id: str | None = None
    github_client_secret: SecretStr | None = None
    github_callback_url: str | None = None
    github_webhook_secret: SecretStr | None = Field(default=None, min_length=32)
    docker_url: str
    docker_target_id: str = "local"
    docker_target_name: str = "Configured Docker"
    docker_bind_host: str = "127.0.0.1"
    docker_tls_enabled: bool = False
    docker_tls_ca_pem: SecretStr | None = None
    docker_tls_certificate_pem: SecretStr | None = None
    docker_tls_private_key_pem: SecretStr | None = None
    postgres_image: str
    postgres_version: str
    advertised_host: str
    local_provider_enabled: bool
    local_target_max_resources: int = Field(gt=0)
    local_target_max_cpu_millis: int = Field(gt=0)
    local_target_max_memory_bytes: int = Field(gt=0)
    local_target_max_storage_bytes: int = Field(gt=0)
    rds_provider_enabled: bool = False
    rds_region: str | None = None
    rds_target_id: str = "aws-rds"
    rds_target_name: str = "AWS RDS PostgreSQL"
    rds_postgres_version: str | None = None
    rds_instance_class: str | None = None
    rds_storage_gib: int | None = Field(default=None, ge=20)
    rds_subnet_group: str | None = None
    rds_security_group_ids: tuple[str, ...] = ()
    rds_ca_certificate_pem: SecretStr | None = None
    rds_cpu_millis: int | None = Field(default=None, gt=0)
    rds_memory_bytes: int | None = Field(default=None, gt=0)
    rds_target_max_resources: int | None = Field(default=None, gt=0)
    rds_target_max_cpu_millis: int | None = Field(default=None, gt=0)
    rds_target_max_memory_bytes: int | None = Field(default=None, gt=0)
    rds_target_max_storage_bytes: int | None = Field(default=None, gt=0)
    ec2_vm_provider_enabled: bool = False
    ec2_vm_region: str | None = None
    ec2_vm_target_id: str = "aws-ec2"
    ec2_vm_target_name: str = "AWS EC2 virtual machines"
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
    ec2_vm_root_volume_gib: int | None = Field(default=None, gt=0)
    ec2_vm_cpu_millis: int | None = Field(default=None, gt=0)
    ec2_vm_memory_bytes: int | None = Field(default=None, gt=0)
    ec2_vm_target_max_resources: int | None = Field(default=None, gt=0)
    ec2_vm_target_max_cpu_millis: int | None = Field(default=None, gt=0)
    ec2_vm_target_max_memory_bytes: int | None = Field(default=None, gt=0)
    ec2_vm_target_max_storage_bytes: int | None = Field(default=None, gt=0)
    build_provider_enabled: bool = False
    build_execution_timeout_seconds: int = Field(default=1800, ge=1, le=14400)
    build_target_isolated: bool = False
    build_target_id: str = "isolated-builder"
    build_target_name: str = "Isolated image builder"
    build_docker_url: str | None = None
    build_tls_ca_pem: SecretStr | None = None
    build_tls_certificate_pem: SecretStr | None = None
    build_tls_private_key_pem: SecretStr | None = None
    build_registry: str | None = None
    build_registry_username: SecretStr | None = None
    build_registry_password: SecretStr | None = None
    build_target_max_resources: int | None = Field(default=None, gt=0)
    build_target_max_cpu_millis: int | None = Field(default=None, gt=0)
    build_target_max_memory_bytes: int | None = Field(default=None, gt=0)
    build_target_max_storage_bytes: int | None = Field(default=None, gt=0)
    deployment_provider_enabled: bool = False
    deployment_target_isolated: bool = False
    deployment_target_id: str = "remote-workload"
    deployment_target_name: str = "Remote container workload"
    deployment_container_runtime: Literal["runsc", "kata"] | None = None
    deployment_docker_url: str | None = None
    deployment_tls_ca_pem: SecretStr | None = None
    deployment_tls_certificate_pem: SecretStr | None = None
    deployment_tls_private_key_pem: SecretStr | None = None
    deployment_registry: str | None = None
    deployment_registry_username: SecretStr | None = None
    deployment_registry_password: SecretStr | None = None
    deployment_ingress_domain: str | None = None
    deployment_ingress_container: str | None = None
    deployment_routing_key: SecretStr | None = Field(default=None, min_length=32)
    deployment_target_max_resources: int | None = Field(default=None, gt=0)
    deployment_target_max_cpu_millis: int | None = Field(default=None, gt=0)
    deployment_target_max_memory_bytes: int | None = Field(default=None, gt=0)
    opa_url: str
    github_api_url: str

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

    @field_validator("postgres_version")
    @classmethod
    def valid_postgres_version(cls, value: str) -> str:
        if not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3})?", value):
            raise ValueError("PostgreSQL version must be a major or major.minor version")
        return value

    @field_validator("docker_target_id")
    @classmethod
    def valid_docker_target_id(cls, value: str) -> str:
        import re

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
        import re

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

    @field_validator("deployment_docker_url")
    @classmethod
    def isolated_deployment_docker_transport(cls, value: str | None) -> str | None:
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
        ):
            raise ValueError(
                "Deployment workload host must use an HTTPS origin without credentials"
            )
        if endpoint.hostname.casefold() == "localhost" or endpoint.hostname.casefold().endswith(
            ".localhost"
        ):
            raise ValueError("Deployment workload host must be a dedicated remote Docker host")
        return value

    @field_validator("deployment_ingress_domain")
    @classmethod
    def valid_deployment_ingress_domain(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.casefold().rstrip(".")
        labels = normalized.split(".")
        if (
            len(normalized) > 253
            or len(labels) < 2
            or any(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) is None
                for label in labels
            )
            or normalized.endswith((".localhost", ".local"))
        ):
            raise ValueError("Deployment ingress must use a valid DNS domain")
        try:
            import ipaddress

            ipaddress.ip_address(normalized)
        except ValueError:
            return normalized
        raise ValueError("Deployment ingress must use a DNS domain, not an IP address")

    @field_validator("build_docker_url")
    @classmethod
    def isolated_build_docker_transport(cls, value: str | None) -> str | None:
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
        ):
            raise ValueError("Image builder must use an HTTPS origin without credentials")
        if endpoint.hostname.casefold() == "localhost" or endpoint.hostname.casefold().endswith(
            ".localhost"
        ):
            raise ValueError("Image builder must use a separate remote Docker host")
        import ipaddress

        try:
            address = ipaddress.ip_address(endpoint.hostname)
        except ValueError:
            address = None
        if address is not None and (
            not address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_unspecified
            or address.is_multicast
            or address.is_reserved
        ):
            raise ValueError("Image builder IP address must be private and routable")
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
        if (self.aws_connection_access_key_id is None) != (
            self.aws_connection_secret_access_key is None
        ):
            raise ValueError(
                "AWS connection access key ID and secret access key must be configured together"
            )
        if self.aws_connection_session_token is not None and (
            self.aws_connection_access_key_id is None
            or self.aws_connection_secret_access_key is None
        ):
            raise ValueError("AWS connection session token requires access key credentials")
        return self

    @model_validator(mode="after")
    def docker_tls_material_matches_transport(self) -> BackendSettings:
        tls_values = (
            self.docker_tls_ca_pem,
            self.docker_tls_certificate_pem,
            self.docker_tls_private_key_pem,
        )
        if self.docker_url.startswith("https://") and not self.docker_tls_enabled:
            raise ValueError("Docker HTTPS requires authenticated TLS to be enabled")
        if self.docker_url.startswith("unix://") and any(value is not None for value in tls_values):
            raise ValueError("Docker TLS material is only valid for an HTTPS endpoint")
        if self.docker_url.startswith("unix://") and self.docker_tls_enabled:
            raise ValueError("Docker TLS must be disabled for a Unix socket")
        if self.docker_url.startswith("unix://"):
            import ipaddress

            try:
                bind_address = ipaddress.ip_address(self.docker_bind_host)
            except ValueError:
                raise ValueError("Local Docker database bind host must be loopback") from None
            if not bind_address.is_loopback:
                raise ValueError("Local Docker database bind host must be loopback")
        present_tls_values = tuple(value is not None for value in tls_values)
        if any(present_tls_values) and not all(present_tls_values):
            raise ValueError("Docker TLS requires a CA, client certificate, and private key")
        if self.docker_url.startswith("https://"):
            import ipaddress

            try:
                bind_address = ipaddress.ip_address(self.docker_bind_host)
                advertised_address = ipaddress.ip_address(self.advertised_host)
            except ValueError:
                raise ValueError("Remote Docker addresses must be private IP addresses") from None
            if (
                not isinstance(bind_address, ipaddress.IPv4Address)
                or bind_address.is_loopback
                or bind_address.is_unspecified
                or bind_address.is_link_local
                or not bind_address.is_private
                or not isinstance(advertised_address, ipaddress.IPv4Address)
                or advertised_address.is_loopback
                or advertised_address.is_unspecified
                or advertised_address.is_link_local
                or not advertised_address.is_private
            ):
                raise ValueError("Remote Docker addresses must be private IP addresses")
        build_tls_values = (
            self.build_tls_ca_pem,
            self.build_tls_certificate_pem,
            self.build_tls_private_key_pem,
        )
        present_build_tls_values = tuple(value is not None for value in build_tls_values)
        if any(present_build_tls_values) and not all(present_build_tls_values):
            raise ValueError("Image builder mutual TLS requires a CA, certificate, and private key")
        if self.build_registry is not None:
            registry_match = re.fullmatch(
                r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)"
                r"(?:\.(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?))*"
                r"(?::([1-9][0-9]{0,4}))?",
                self.build_registry,
            )
            if (
                not registry_match
                or self.build_registry != self.build_registry.casefold()
                or len(self.build_registry) > 255
                or (registry_match.group(1) is not None and int(registry_match.group(1)) > 65535)
            ):
                raise ValueError("OCI registry host is invalid")
        build_registry_credentials = (
            self.build_registry_username,
            self.build_registry_password,
        )
        if (build_registry_credentials[0] is None) != (build_registry_credentials[1] is None):
            raise ValueError("OCI registry username and password must be configured together")
        if self.build_provider_enabled:
            if not self.build_target_isolated:
                raise ValueError(
                    "Image builds require an operator-confirmed dedicated isolated target"
                )
            if self.build_docker_url is None or self.build_registry is None:
                raise ValueError(
                    "Enabled image builds require a remote Docker host and OCI registry"
                )
            if self.build_target_id == self.docker_target_id:
                raise ValueError("Image build and database targets must be separate")
            if self.docker_url.startswith("https://") and self.build_docker_url is not None:
                from urllib.parse import urlsplit

                database_endpoint = urlsplit(self.docker_url)
                builder_endpoint = urlsplit(self.build_docker_url)
                if (
                    database_endpoint.hostname == builder_endpoint.hostname
                    and database_endpoint.port == builder_endpoint.port
                ):
                    raise ValueError("Image build and database endpoints must be separate")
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
            if (
                self.build_target_max_resources > self.build_target_max_cpu_millis
                or self.build_target_max_resources > self.build_target_max_memory_bytes
            ):
                raise ValueError(
                    "Image build target CPU and memory must provide a positive share per slot"
                )

        deployment_tls_values = (
            self.deployment_tls_ca_pem,
            self.deployment_tls_certificate_pem,
            self.deployment_tls_private_key_pem,
        )
        present_deployment_tls = tuple(value is not None for value in deployment_tls_values)
        if any(present_deployment_tls) and not all(present_deployment_tls):
            raise ValueError("Deployment target mutual TLS requires a CA, certificate, and key")
        if self.deployment_docker_url is None and any(present_deployment_tls):
            raise ValueError("Deployment target TLS material requires its Docker endpoint")
        if self.deployment_docker_url is not None and not all(present_deployment_tls):
            raise ValueError("Deployment Docker endpoint requires complete mutual TLS material")
        if self.deployment_registry is not None:
            deployment_registry_match = re.fullmatch(
                r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)"
                r"(?:\.(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?))*"
                r"(?::([1-9][0-9]{0,4}))?",
                self.deployment_registry,
            )
            if (
                deployment_registry_match is None
                or self.deployment_registry != self.deployment_registry.casefold()
                or len(self.deployment_registry) > 255
                or (
                    deployment_registry_match.group(1) is not None
                    and int(deployment_registry_match.group(1)) > 65535
                )
            ):
                raise ValueError("Deployment OCI registry host is invalid")
        deployment_credentials = (
            self.deployment_registry_username,
            self.deployment_registry_password,
        )
        if (deployment_credentials[0] is None) != (deployment_credentials[1] is None):
            raise ValueError("Deployment registry pull credentials must be configured together")
        if self.deployment_provider_enabled:
            if self.deployment_container_runtime is None:
                raise ValueError(
                    "Enabled deployments require an explicit runsc or kata sandbox runtime"
                )
            if not self.deployment_target_isolated:
                raise ValueError("Application deployments require a dedicated workload target")
            if self.deployment_target_id == self.build_target_id:
                raise ValueError("Application deployment and build targets must differ")
            if self.deployment_target_id == self.docker_target_id:
                docker_tls = tuple(
                    value.get_secret_value() if value is not None else None
                    for value in (
                        self.docker_tls_ca_pem,
                        self.docker_tls_certificate_pem,
                        self.docker_tls_private_key_pem,
                    )
                )
                deployment_tls = tuple(
                    value.get_secret_value() if value is not None else None
                    for value in deployment_tls_values
                )
                if (
                    not self.local_provider_enabled
                    or self.deployment_docker_url != self.docker_url
                    or docker_tls != deployment_tls
                ):
                    raise ValueError(
                        "Shared database and deployment targets must use the same Docker Engine "
                        "and TLS identity"
                    )
            if (
                self.deployment_ingress_domain is None
                or self.deployment_registry is None
                or self.deployment_target_max_resources is None
                or self.deployment_target_max_cpu_millis is None
                or self.deployment_target_max_memory_bytes is None
            ):
                raise ValueError(
                    "Enabled deployments require an approved ingress, registry, and target capacity"
                )
            if self.build_provider_enabled:
                if self.build_registry != self.deployment_registry:
                    raise ValueError(
                        "Deployment target registry must match published build artifacts"
                    )
                if self.build_docker_url is not None and self.deployment_docker_url is not None:
                    build_endpoint = urlsplit(self.build_docker_url)
                    workload_endpoint = urlsplit(self.deployment_docker_url)
                    if (
                        build_endpoint.hostname == workload_endpoint.hostname
                        and build_endpoint.port == workload_endpoint.port
                    ):
                        raise ValueError("Build and workload Docker endpoints must be separate")
        elif any(
            value is not None
            for value in (
                self.deployment_docker_url,
                *deployment_tls_values,
                self.deployment_registry_username,
                self.deployment_registry_password,
                self.deployment_routing_key,
                self.deployment_ingress_container,
            )
        ):
            raise ValueError("Deployment worker credentials require the provider to be enabled")
        if self.ec2_vm_provider_enabled:
            required_vm_values = (
                self.ec2_vm_region,
                self.ec2_vm_image_id,
                self.ec2_vm_image_owner_id,
                self.ec2_vm_image_version,
                self.ec2_vm_instance_type,
                self.ec2_vm_subnet_id,
                self.ec2_vm_instance_profile_arn,
                self.ec2_vm_root_device_name,
                self.ec2_vm_root_volume_gib,
                self.ec2_vm_cpu_millis,
                self.ec2_vm_memory_bytes,
                self.ec2_vm_target_max_resources,
                self.ec2_vm_target_max_cpu_millis,
                self.ec2_vm_target_max_memory_bytes,
                self.ec2_vm_target_max_storage_bytes,
            )
            if any(value is None for value in required_vm_values) or not (
                self.ec2_vm_security_group_ids
            ):
                raise ValueError("Enabled EC2 provisioning requires complete target settings")
            if (
                not re.fullmatch(r"[a-z]{2}(?:-[a-z0-9]+)+-[0-9]", self.ec2_vm_region or "")
                or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,99}", self.ec2_vm_target_id)
                or not self.ec2_vm_target_name.strip()
                or self.ec2_vm_target_name != self.ec2_vm_target_name.strip()
                or len(self.ec2_vm_target_name) > 100
                or not re.fullmatch(r"ami-[0-9a-f]{8,17}", self.ec2_vm_image_id or "")
                or not re.fullmatch(r"[0-9]{12}", self.ec2_vm_image_owner_id or "")
                or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,49}", self.ec2_vm_image_version or "")
                or not re.fullmatch(r"[a-z][0-9][a-z0-9.]{0,20}", self.ec2_vm_instance_type or "")
                or not re.fullmatch(r"subnet-[0-9a-f]{8,17}", self.ec2_vm_subnet_id or "")
                or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,99}", self.ec2_vm_network_profile_id)
                or len(set(self.ec2_vm_security_group_ids)) != len(self.ec2_vm_security_group_ids)
                or len(set(self.ec2_vm_allowed_peer_security_group_ids))
                != len(self.ec2_vm_allowed_peer_security_group_ids)
                or bool(
                    set(self.ec2_vm_security_group_ids)
                    & set(self.ec2_vm_allowed_peer_security_group_ids)
                )
                or any(
                    not re.fullmatch(r"sg-[0-9a-f]{8,17}", item)
                    for item in (
                        *self.ec2_vm_security_group_ids,
                        *self.ec2_vm_allowed_peer_security_group_ids,
                    )
                )
                or not re.fullmatch(
                    r"arn:aws(?:-[a-z]+){0,2}:iam::[0-9]{12}:instance-profile/"
                    r"[A-Za-z0-9+=,.@_/-]{1,128}",
                    self.ec2_vm_instance_profile_arn or "",
                )
                or not re.fullmatch(
                    r"/dev/[a-zA-Z0-9._/-]{1,120}", self.ec2_vm_root_device_name or ""
                )
                or self.ec2_vm_root_volume_gib is None
                or not 8 <= self.ec2_vm_root_volume_gib <= 1024
                or self.ec2_vm_target_id
                in {self.docker_target_id, self.build_target_id, self.deployment_target_id}
            ):
                raise ValueError("EC2 virtual machine target configuration is invalid")
            assert self.ec2_vm_cpu_millis is not None
            assert self.ec2_vm_memory_bytes is not None
            assert self.ec2_vm_root_volume_gib is not None
            assert self.ec2_vm_target_max_resources is not None
            assert self.ec2_vm_target_max_cpu_millis is not None
            assert self.ec2_vm_target_max_memory_bytes is not None
            assert self.ec2_vm_target_max_storage_bytes is not None
            if (
                self.ec2_vm_target_max_resources > self.ec2_vm_target_max_cpu_millis
                or self.ec2_vm_target_max_resources > self.ec2_vm_target_max_memory_bytes
                or self.ec2_vm_cpu_millis * self.ec2_vm_target_max_resources
                > self.ec2_vm_target_max_cpu_millis
                or self.ec2_vm_memory_bytes * self.ec2_vm_target_max_resources
                > self.ec2_vm_target_max_memory_bytes
                or self.ec2_vm_root_volume_gib * 1024**3 * self.ec2_vm_target_max_resources
                > self.ec2_vm_target_max_storage_bytes
            ):
                raise ValueError("EC2 virtual machine target capacity is inconsistent")
        if self.rds_provider_enabled:
            if self.installation_id is None or (
                self.resource_key is None and not self.worker_runtime
            ):
                raise ValueError(
                    "Enabled AWS RDS provisioning requires installation identity and "
                    "encrypted credential storage"
                )
            required_rds_values = (
                self.rds_region,
                self.rds_postgres_version,
                self.rds_instance_class,
                self.rds_storage_gib,
                self.rds_subnet_group,
                self.rds_cpu_millis,
                self.rds_memory_bytes,
                self.rds_target_max_resources,
                self.rds_target_max_cpu_millis,
                self.rds_target_max_memory_bytes,
                self.rds_target_max_storage_bytes,
            )
            if any(value is None for value in required_rds_values) or not (
                self.rds_security_group_ids
            ):
                raise ValueError("Enabled AWS RDS provisioning requires complete target settings")
            assert self.rds_storage_gib is not None
            assert self.rds_target_max_resources is not None
            assert self.rds_cpu_millis is not None
            assert self.rds_memory_bytes is not None
            assert self.rds_target_max_cpu_millis is not None
            assert self.rds_target_max_memory_bytes is not None
            assert self.rds_target_max_storage_bytes is not None
            if (
                not re.fullmatch(r"[a-z]{2}(?:-[a-z0-9]+)+-[0-9]", self.rds_region or "")
                or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,99}", self.rds_target_id)
                or not self.rds_target_name.strip()
                or self.rds_target_name != self.rds_target_name.strip()
                or len(self.rds_target_name) > 100
                or not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3})?", self.rds_postgres_version or "")
                or not re.fullmatch(r"db\.[a-z0-9.]+", self.rds_instance_class or "")
                or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9-]{0,254}", self.rds_subnet_group or "")
                or len(set(self.rds_security_group_ids)) != len(self.rds_security_group_ids)
                or any(
                    not re.fullmatch(r"sg-[0-9a-f]{8,17}", item)
                    for item in self.rds_security_group_ids
                )
                or self.rds_target_id == self.docker_target_id
                or (self.build_provider_enabled and self.rds_target_id == self.build_target_id)
                or (
                    self.deployment_provider_enabled
                    and self.rds_target_id == self.deployment_target_id
                )
                or (self.ec2_vm_provider_enabled and self.rds_target_id == self.ec2_vm_target_id)
            ):
                raise ValueError("AWS RDS PostgreSQL target configuration is invalid")
            if self.rds_ca_certificate_pem is not None and (
                "-----BEGIN CERTIFICATE-----" not in self.rds_ca_certificate_pem.get_secret_value()
                or "-----END CERTIFICATE-----" not in self.rds_ca_certificate_pem.get_secret_value()
            ):
                raise ValueError("AWS RDS CA certificate is invalid")
            if (
                self.rds_cpu_millis * self.rds_target_max_resources > self.rds_target_max_cpu_millis
                or self.rds_memory_bytes * self.rds_target_max_resources
                > self.rds_target_max_memory_bytes
                or self.rds_storage_gib * 1024**3 * self.rds_target_max_resources
                > self.rds_target_max_storage_bytes
            ):
                raise ValueError("AWS RDS target capacity is inconsistent")
        return self

    @model_validator(mode="after")
    def approved_postgres_image_matches_version(self) -> BackendSettings:
        image = self.postgres_image
        if (
            not isinstance(image, str)
            or not image
            or image != image.strip()
            or any(character.isspace() or ord(character) < 32 for character in image)
        ):
            raise ValueError("Approved PostgreSQL image reference is invalid")
        if "@" in image:
            image_name_and_tag, digest = image.rsplit("@", maxsplit=1)
            if re.fullmatch(r"sha256:[0-9a-f]{64}", digest) is None:
                raise ValueError("Approved PostgreSQL image digest is invalid")
        else:
            image_name_and_tag = image
        last_component = image_name_and_tag.rsplit("/", maxsplit=1)[-1]
        if ":" in last_component:
            image_version = last_component.rsplit(":", maxsplit=1)[-1]
            version_prefix = self.postgres_version
            if not (
                image_version == version_prefix
                or image_version.startswith(version_prefix + ".")
                or image_version.startswith(version_prefix + "-")
            ):
                raise ValueError("Approved PostgreSQL image tag does not match its version")
        elif "@" not in image:
            raise ValueError("Approved PostgreSQL image must have a version tag or digest")
        return self
