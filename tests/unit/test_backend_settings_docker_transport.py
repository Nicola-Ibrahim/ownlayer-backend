"""Docker target transport configuration fails closed without authenticated TLS."""

import os
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError

import worker.providers.aws.ec2_vm as aws_ec2_provider
import worker.providers.aws.rds_postgres as aws_rds_provider
import worker.providers.docker.postgres as docker_provider
from backend_settings import BackendSettings
from hub.domain.resources.target import TargetCapability
from hub.infra.resource_catalog import create_approved_resource_catalog
from worker.composition import WorkerBackendSettings
from worker.dependencies import ApplicationWorkerProvider, ResourceWorkerProvider
from worker.settings import InfrastructureWorkerSettings, ServerVerificationWorkerSettings


def values(**overrides: object) -> dict[str, object]:
    settings: dict[str, object] = {
        "environment": "test",
        "token_pepper": "t" * 32,
        "resource_key_id": "resource-v1",
        "docker_url": "unix:///var/run/docker.sock",
        "postgres_image": "postgres:16",
        "postgres_version": "16",
        "advertised_host": "127.0.0.1",
        "local_provider_enabled": False,
        "local_target_max_resources": 10,
        "local_target_max_cpu_millis": 1000,
        "local_target_max_memory_bytes": 1_000_000_000,
        "local_target_max_storage_bytes": 2_000_000_000,
        "opa_url": "http://opa:8181",
        "github_api_url": "https://api.github.com",
    }
    settings.update(overrides)
    return settings


def test_docker_over_plaintext_tcp_is_rejected() -> None:
    with pytest.raises(ValidationError, match="Unix socket or verified HTTPS"):
        BackendSettings(**values(docker_url="tcp://docker.example:2375"))


def test_resource_worker_adapters_remain_inactive_until_a_provider_is_enabled() -> None:
    settings = BackendSettings(**values())
    providers = ResourceWorkerProvider()

    assert providers.resource_execution_repository(ServerVerificationWorkerSettings(), None) is None
    assert list(providers.resource_providers(settings)) == [{}]


def test_worker_does_not_load_interactive_github_oauth_settings(monkeypatch) -> None:
    monkeypatch.setenv("BACKEND_GITHUB_APP_SLUG", "test-app")
    monkeypatch.setenv("BACKEND_GITHUB_CLIENT_ID", "test-client")
    monkeypatch.setenv("BACKEND_GITHUB_CLIENT_SECRET", "test-secret")
    monkeypatch.setenv("BACKEND_GITHUB_CALLBACK_URL", "https://example.test/callback")
    monkeypatch.setenv("BACKEND_GITHUB_WEBHOOK_SECRET", "test-webhook-secret")

    settings = WorkerBackendSettings(**values())

    assert settings.github_app_slug is None
    assert settings.github_client_id is None
    assert settings.github_client_secret is None
    assert settings.github_callback_url is None
    assert settings.github_webhook_secret is None


def test_worker_settings_do_not_load_backend_resource_encryption_key(monkeypatch) -> None:
    settings_values = rds_values(
        rds_ca_certificate_pem="-----BEGIN CERTIFICATE-----\ntest\n-----END CERTIFICATE-----"
    )
    settings_values.pop("resource_key")
    settings_values.pop("resource_key_id")
    monkeypatch.setenv("BACKEND_RESOURCE_KEY", "b" * 32)
    monkeypatch.setenv("BACKEND_RESOURCE_KEY_ID", "backend-resource-key")

    settings = WorkerBackendSettings(**settings_values)

    assert settings.resource_key is None
    assert settings.resource_key_id == "worker-execution"


def test_postgres_version_must_be_an_explicit_major_or_major_minor_version() -> None:
    assert (
        BackendSettings(
            **values(postgres_image="postgres:16.4-alpine", postgres_version="16.4")
        ).postgres_version
        == "16.4"
    )
    with pytest.raises(ValidationError, match="PostgreSQL version"):
        BackendSettings(**values(postgres_version="latest"))
    with pytest.raises(ValidationError, match="does not match its version"):
        BackendSettings(**values(postgres_image="postgres:17", postgres_version="16"))


def test_postgres_digest_image_requires_an_explicit_valid_version():
    configured = BackendSettings(
        **values(postgres_image="registry.example/postgres@sha256:" + "a" * 64)
    )
    assert configured.postgres_version == "16"
    with pytest.raises(ValidationError, match="digest is invalid"):
        BackendSettings(**values(postgres_image="postgres@sha256:invalid"))


def test_github_app_identity_and_private_key_are_optional_but_paired():
    configured = BackendSettings(
        **values(github_app_id="12345", github_app_private_key="private-key")
    )
    assert configured.github_app_id == "12345"
    assert configured.github_app_private_key is not None
    with pytest.raises(ValidationError, match="configured together"):
        BackendSettings(**values(github_app_id="12345"))
    with pytest.raises(ValidationError, match="numeric"):
        BackendSettings(**values(github_app_id="not-numeric", github_app_private_key="key"))


def test_github_interactive_authorization_requires_app_credentials():
    with pytest.raises(ValidationError, match="required for interactive authorization"):
        BackendSettings(
            **values(
                github_app_slug="ownlayer",
                github_client_id="Iv1.test",
                github_client_secret="secret",
                github_callback_url="https://api.example.com/source-control/github/complete",
            )
        )


def test_customer_server_credential_key_is_optional_but_paired_and_has_safe_key_id():
    credential_key = Fernet.generate_key().decode()
    configured = BackendSettings(
        **values(
            customer_server_credential_key=credential_key,
            customer_server_credential_key_id="customer-ssh-v1",
        )
    )
    assert configured.customer_server_credential_key is not None
    assert configured.customer_server_credential_key_id == "customer-ssh-v1"
    assert not configured.customer_server_execution_enabled
    enabled = BackendSettings(
        **values(
            customer_server_credential_key=credential_key,
            customer_server_credential_key_id="customer-ssh-v1",
            customer_server_execution_enabled=True,
        )
    )
    assert enabled.customer_server_execution_enabled
    with pytest.raises(ValidationError, match="Enabled customer server execution"):
        BackendSettings(**values(customer_server_execution_enabled=True))
    with pytest.raises(ValidationError, match="configured together"):
        BackendSettings(**values(customer_server_credential_key=credential_key))
    with pytest.raises(ValidationError, match="key ID is invalid"):
        BackendSettings(
            **values(
                customer_server_credential_key=credential_key,
                customer_server_credential_key_id="invalid key id",
            )
        )


def test_infrastructure_worker_server_capability_uses_backend_context_credentials():
    assert not InfrastructureWorkerSettings().customer_server_execution_enabled
    enabled = InfrastructureWorkerSettings(
        customer_server_execution_enabled=True,
    )
    assert enabled.customer_server_execution_enabled


def test_application_worker_uses_backend_context_without_worker_database_credentials():
    settings = ServerVerificationWorkerSettings(
        configuration_enabled=True,
        database_url=None,
        backend_context_url="http://internal-execution-api:8081",
        backend_context_token="worker-context-token-that-is-long-enough",
    )

    assert settings.database_url is None
    assert settings.configuration_enabled
    assert settings.backend_context_url == "http://internal-execution-api:8081"


def test_worker_backend_settings_never_load_server_credential_encryption_key():
    settings = WorkerBackendSettings(
        **values(
            customer_server_execution_enabled=True,
            customer_server_credential_key=Fernet.generate_key().decode(),
            customer_server_credential_key_id="customer-ssh-v1",
        )
    )

    assert settings.customer_server_execution_enabled
    assert settings.customer_server_credential_key is None
    assert settings.customer_server_credential_key_id is None


def test_aws_connection_credentials_are_optional_but_must_be_complete():
    default = BackendSettings(**values())
    assert default.aws_connection_access_key_id is None
    configured = BackendSettings(
        **values(
            aws_connection_access_key_id="verification-access-key",
            aws_connection_secret_access_key="verification-secret-key",
            aws_connection_session_token="verification-session-token",
        )
    )
    assert configured.aws_connection_access_key_id is not None
    assert configured.aws_connection_secret_access_key is not None
    with pytest.raises(ValidationError, match="must be configured together"):
        BackendSettings(**values(aws_connection_access_key_id="incomplete"))
    with pytest.raises(ValidationError, match="session token requires access key"):
        BackendSettings(**values(aws_connection_session_token="incomplete"))


def test_docker_target_identity_is_operator_configurable() -> None:
    settings = BackendSettings(
        **values(docker_target_id="region_eu_1", docker_target_name="EU Workload Host")
    )
    assert settings.docker_target_id == "region_eu_1"
    assert settings.docker_target_name == "EU Workload Host"

    with pytest.raises(ValidationError, match="identity is invalid"):
        BackendSettings(**values(docker_target_id="EU / host"))


def ec2_values(**overrides: object) -> dict[str, object]:
    settings = values(
        ec2_vm_provider_enabled=True,
        ec2_vm_region="eu-central-1",
        ec2_vm_image_id="ami-0123456789abcdef0",
        ec2_vm_image_owner_id="123456789012",
        ec2_vm_image_version="al2023-2026-01",
        ec2_vm_instance_type="t3.small",
        ec2_vm_subnet_id="subnet-0123456789abcdef0",
        ec2_vm_security_group_ids=("sg-0123456789abcdef0",),
        ec2_vm_instance_profile_arn=("arn:aws:iam::123456789012:instance-profile/devhub-vm"),
        ec2_vm_root_device_name="/dev/xvda",
        ec2_vm_root_volume_gib=32,
        ec2_vm_cpu_millis=2000,
        ec2_vm_memory_bytes=2 * 1024**3,
        ec2_vm_target_max_resources=2,
        ec2_vm_target_max_cpu_millis=4000,
        ec2_vm_target_max_memory_bytes=4 * 1024**3,
        ec2_vm_target_max_storage_bytes=64 * 1024**3,
    )
    settings.update(overrides)
    return settings


def test_ec2_target_requires_approved_image_owner_and_full_disk_capacity() -> None:
    configured = BackendSettings(**ec2_values())
    assert configured.ec2_vm_provider_enabled

    with pytest.raises(ValidationError, match="complete target settings"):
        BackendSettings(**ec2_values(ec2_vm_image_owner_id=None))

    with pytest.raises(ValidationError, match="capacity is inconsistent"):
        BackendSettings(**ec2_values(ec2_vm_target_max_storage_bytes=63 * 1024**3))

    with pytest.raises(ValidationError, match="target configuration is invalid"):
        BackendSettings(
            **ec2_values(ec2_vm_allowed_peer_security_group_ids=("sg-0123456789abcdef0",))
        )
    with pytest.raises(ValidationError, match="target configuration is invalid"):
        BackendSettings(
            **ec2_values(
                ec2_vm_allowed_peer_security_group_ids=(
                    "sg-fedcba9876543210",
                    "sg-fedcba9876543210",
                )
            )
        )
    with pytest.raises(ValidationError, match="target configuration is invalid"):
        BackendSettings(
            **ec2_values(ec2_vm_allowed_peer_security_group_ids=("not-a-security-group",))
        )


def test_ec2_worker_passes_allowed_peer_groups_to_provider(monkeypatch) -> None:
    settings = BackendSettings(
        **ec2_values(ec2_vm_allowed_peer_security_group_ids=("sg-fedcba9876543210",))
    )
    captured = {}

    class FakeProvider:
        def close(self):
            pass

    monkeypatch.setattr(
        aws_ec2_provider.AwsEc2VirtualMachineProvider,
        "from_aws_default_chain",
        lambda **kwargs: captured.update(kwargs) or FakeProvider(),
    )
    providers = ResourceWorkerProvider().resource_providers(settings)
    configured = next(providers)

    assert tuple(configured) == (settings.ec2_vm_target_id,)
    assert captured["security_group_ids"] == ("sg-0123456789abcdef0",)
    assert captured["allowed_peer_security_group_ids"] == ("sg-fedcba9876543210",)
    providers.close()


def rds_values(**overrides: object) -> dict[str, object]:
    settings = values(
        installation_id=uuid4(),
        resource_key="k" * 32,
        rds_provider_enabled=True,
        rds_region="eu-central-1",
        rds_postgres_version="16.4",
        rds_instance_class="db.t4g.micro",
        rds_storage_gib=20,
        rds_subnet_group="private-databases",
        rds_security_group_ids=("sg-0123456789abcdef0",),
        rds_cpu_millis=1000,
        rds_memory_bytes=1024**3,
        rds_target_max_resources=2,
        rds_target_max_cpu_millis=2000,
        rds_target_max_memory_bytes=2 * 1024**3,
        rds_target_max_storage_bytes=40 * 1024**3,
    )
    settings.update(overrides)
    return settings


def test_rds_configuration_is_disabled_by_default_and_requires_network_capacity():
    assert not BackendSettings(**values()).rds_provider_enabled

    configured = BackendSettings(**rds_values())
    assert configured.rds_provider_enabled
    assert configured.rds_target_id == "aws-rds"

    with pytest.raises(ValidationError, match="complete target settings"):
        BackendSettings(**rds_values(rds_security_group_ids=()))
    with pytest.raises(ValidationError, match="capacity is inconsistent"):
        BackendSettings(**rds_values(rds_target_max_storage_bytes=39 * 1024**3))
    with pytest.raises(ValidationError, match="encrypted credential storage"):
        BackendSettings(**rds_values(resource_key=None))
    with pytest.raises(ValidationError, match="target configuration"):
        BackendSettings(**rds_values(rds_target_id="local"))

    catalog = create_approved_resource_catalog(configured)
    option = catalog.require_option(
        template_id="postgres", version="16.4", target_id="aws-rds", size_id="db.t4g.micro"
    )
    target = catalog.require_target("aws-rds")
    assert option.requestable
    assert catalog.require_target(option.target_id).provider.value == "aws_rds"
    assert target.provisioning_timeout.total_seconds() == 2 * 60 * 60


def test_rds_ca_certificate_is_worker_only_and_required_when_enabled():
    with pytest.raises(ValidationError, match="worker-only RDS CA bundle"):
        WorkerBackendSettings(**rds_values())

    worker = WorkerBackendSettings(
        **rds_values(
            rds_ca_certificate_pem=("-----BEGIN CERTIFICATE-----\ntest\n-----END CERTIFICATE-----")
        )
    )
    assert worker.rds_ca_certificate_pem is not None
    with pytest.raises(ValidationError, match="CA certificate is invalid"):
        WorkerBackendSettings(**rds_values(rds_ca_certificate_pem="not-a-certificate"))


def test_rds_worker_adapter_is_constructed_from_configuration_without_live_aws(monkeypatch):
    settings = WorkerBackendSettings(
        **rds_values(
            rds_ca_certificate_pem=("-----BEGIN CERTIFICATE-----\ntest\n-----END CERTIFICATE-----")
        )
    )
    captured = {}

    class FakeProvider:
        closed = False

        def close(self):
            self.closed = True

    fake_provider = FakeProvider()

    def create_provider(**kwargs):
        captured.update(kwargs)
        return fake_provider

    monkeypatch.setattr(
        aws_rds_provider.AwsRdsPostgresProvider,
        "from_aws_default_chain",
        create_provider,
    )
    providers = ResourceWorkerProvider().resource_providers(settings)
    configured = next(providers)
    assert tuple(configured) == ("aws-rds",)
    assert captured["region"] == "eu-central-1"
    assert captured["subnet_group"] == "private-databases"
    assert captured["security_group_ids"] == ("sg-0123456789abcdef0",)
    providers.close()
    assert fake_provider.closed


def test_remote_docker_requires_mutual_tls_and_private_addresses() -> None:
    with pytest.raises(ValidationError, match="complete Docker mutual TLS material"):
        WorkerBackendSettings(
            **values(
                docker_url="https://docker.internal:2376",
                docker_bind_host="10.42.0.10",
                docker_tls_enabled=True,
                advertised_host="10.42.0.10",
            )
        )

    api_settings = BackendSettings(
        **values(
            docker_url="https://docker.internal:2376",
            docker_bind_host="10.42.0.10",
            docker_tls_enabled=True,
            advertised_host="10.42.0.10",
        )
    )
    assert api_settings.docker_tls_private_key_pem is None

    configured = BackendSettings(
        **values(
            docker_url="https://docker.internal:2376",
            docker_bind_host="10.42.0.10",
            docker_tls_enabled=True,
            advertised_host="10.42.0.10",
            docker_tls_ca_pem="trusted-ca",
            docker_tls_certificate_pem="worker-certificate",
            docker_tls_private_key_pem="worker-private-key",
        )
    )
    assert configured.docker_url == "https://docker.internal:2376"

    with pytest.raises(ValidationError, match="private IP addresses"):
        BackendSettings(
            **values(
                docker_url="https://docker.internal:2376",
                docker_bind_host="0.0.0.0",
                docker_tls_enabled=True,
                advertised_host="10.42.0.10",
                docker_tls_ca_pem="trusted-ca",
                docker_tls_certificate_pem="worker-certificate",
                docker_tls_private_key_pem="worker-private-key",
            )
        )


def test_worker_scope_closes_docker_client_and_removes_tls_material(monkeypatch) -> None:
    client_state: dict[str, bool] = {}

    class Client:
        def __init__(self, *, base_url, timeout, tls):
            client_state["configured"] = base_url == "https://docker.internal:2376" and tls.verify

        def close(self):
            client_state["closed"] = True

    monkeypatch.setattr(docker_provider.docker, "DockerClient", Client)
    settings = WorkerBackendSettings(
        **values(
            docker_url="https://docker.internal:2376",
            docker_bind_host="10.42.0.10",
            docker_tls_enabled=True,
            advertised_host="10.42.0.10",
            docker_tls_ca_pem="trusted-ca",
            docker_tls_certificate_pem="worker-certificate",
            docker_tls_private_key_pem="worker-private-key",
            local_provider_enabled=True,
            installation_id=uuid4(),
        )
    )

    provider_scope = ResourceWorkerProvider().resource_providers(settings)
    providers = next(provider_scope)
    provider = providers[settings.docker_target_id]
    directory = provider._tls_directory.name
    assert client_state["configured"]
    provider_scope.close()
    assert client_state["closed"]
    assert not os.path.exists(directory)


def build_values(**overrides: object) -> dict[str, object]:
    settings = values(
        build_provider_enabled=True,
        build_target_isolated=True,
        build_target_id="isolated-builder",
        build_docker_url="https://builder.internal:2376",
        build_registry="ghcr.io",
        build_target_max_resources=2,
        build_target_max_cpu_millis=2000,
        build_target_max_memory_bytes=2_000_000_000,
        build_target_max_storage_bytes=10_000_000_000,
    )
    settings.update(overrides)
    return settings


def test_image_build_requires_a_distinct_remote_target_and_explicit_capacity() -> None:
    settings = BackendSettings(**build_values())
    assert settings.build_provider_enabled is True
    assert settings.build_tls_private_key_pem is None
    with pytest.raises(ValidationError, match="dedicated isolated target"):
        BackendSettings(**build_values(build_target_isolated=False))
    with pytest.raises(ValidationError, match="separate"):
        BackendSettings(**build_values(build_target_id="local"))
    with pytest.raises(ValidationError, match="positive share per slot"):
        BackendSettings(**build_values(build_target_max_resources=2500))
    with pytest.raises(ValidationError, match="explicit target capacity"):
        BackendSettings(**build_values(build_target_max_resources=None))
    with pytest.raises(ValidationError, match="remote Docker host"):
        BackendSettings(**build_values(build_docker_url="https://localhost:2376"))
    with pytest.raises(ValidationError, match="private and routable"):
        BackendSettings(**build_values(build_docker_url="https://8.8.8.8:2376"))
    with pytest.raises(ValidationError, match="endpoints must be separate"):
        BackendSettings(
            **build_values(
                docker_url="https://builder.internal:2376",
                docker_bind_host="10.42.0.10",
                docker_tls_enabled=True,
                advertised_host="10.42.0.10",
                build_docker_url="https://builder.internal:2376",
            )
        )


def test_ecr_build_uses_worker_identity_without_static_registry_tokens() -> None:
    settings = BackendSettings(
        **build_values(build_registry="123456789012.dkr.ecr.eu-central-1.amazonaws.com")
    )
    assert settings.build_registry_username is None
    assert settings.build_registry_password is None

    worker = WorkerBackendSettings(
        **build_values(
            build_registry="123456789012.dkr.ecr.eu-central-1.amazonaws.com",
            build_tls_ca_pem="trusted-ca",
            build_tls_certificate_pem="worker-certificate",
            build_tls_private_key_pem="worker-private-key",
        )
    )
    assert worker.build_provider_enabled

    with pytest.raises(ValidationError, match="worker AWS identity"):
        WorkerBackendSettings(
            **build_values(
                build_registry="123456789012.dkr.ecr.eu-central-1.amazonaws.com",
                build_tls_ca_pem="trusted-ca",
                build_tls_certificate_pem="worker-certificate",
                build_tls_private_key_pem="worker-private-key",
                build_registry_username="AWS",
                build_registry_password="expired-token",
            )
        )


def test_build_secrets_are_worker_only_and_worker_requires_all_credentials() -> None:
    api_settings = BackendSettings(**build_values())
    assert api_settings.build_registry_username is None
    assert api_settings.build_tls_private_key_pem is None

    with pytest.raises(ValidationError, match="worker-only Docker TLS"):
        WorkerBackendSettings(**build_values())

    worker = WorkerBackendSettings(
        **build_values(
            build_tls_ca_pem="trusted-ca",
            build_tls_certificate_pem="worker-certificate",
            build_tls_private_key_pem="worker-private-key",
            build_registry_username="publisher",
            build_registry_password="registry-secret",
        )
    )
    assert worker.build_registry_password is not None


def test_worker_image_builder_owns_tls_files_and_client_lifecycle(monkeypatch) -> None:
    state: dict[str, object] = {}

    class Builder:
        def __init__(self, **arguments):
            state["arguments"] = arguments

        def close(self):
            state["closed"] = True

    monkeypatch.setattr("worker.dependencies.DockerImageBuilder", Builder)
    settings = WorkerBackendSettings(
        **build_values(
            build_tls_ca_pem="trusted-ca",
            build_tls_certificate_pem="builder-client",
            build_tls_private_key_pem="builder-private-key",
            build_registry_username="publisher",
            build_registry_password="registry-secret",
        )
    )

    builder_scope = ApplicationWorkerProvider().image_builder(settings)
    next(builder_scope)
    arguments = state["arguments"]
    assert arguments["docker_url"] == "https://builder.internal:2376"
    assert arguments["tls_private_key_pem"] == "builder-private-key"
    assert arguments["registry_authenticator"].credentials().password == "registry-secret"
    assert arguments["max_cpu_millis"] == 1000
    assert arguments["max_memory_bytes"] == 1_000_000_000
    builder_scope.close()
    assert state["closed"] is True


def test_enabled_deployments_require_explicit_sandbox_runtime() -> None:
    settings_values = values(
        deployment_provider_enabled=True,
        deployment_target_isolated=True,
        deployment_registry="registry.example.test",
        deployment_ingress_domain="preview.example.test",
        deployment_target_max_resources=10,
        deployment_target_max_cpu_millis=8000,
        deployment_target_max_memory_bytes=8_000_000_000,
    )
    with pytest.raises(ValidationError, match="explicit runsc or kata sandbox runtime"):
        BackendSettings(**settings_values)

    configured = BackendSettings(**settings_values, deployment_container_runtime="runsc")
    assert configured.deployment_container_runtime == "runsc"

    with pytest.raises(ValidationError):
        BackendSettings(**settings_values, deployment_container_runtime="runc")


def test_shared_database_deployment_target_requires_the_same_authenticated_engine() -> None:
    settings_values = values(
        installation_id=uuid4(),
        resource_key="k" * 32,
        local_provider_enabled=True,
        docker_url="https://docker.internal:2376",
        docker_target_id="shared-engine",
        docker_bind_host="10.42.0.10",
        advertised_host="10.42.0.10",
        docker_tls_enabled=True,
        docker_tls_ca_pem="trusted-ca",
        docker_tls_certificate_pem="client-certificate",
        docker_tls_private_key_pem="client-key",
        deployment_provider_enabled=True,
        deployment_target_isolated=True,
        deployment_target_id="shared-engine",
        deployment_docker_url="https://docker.internal:2376",
        deployment_tls_ca_pem="trusted-ca",
        deployment_tls_certificate_pem="client-certificate",
        deployment_tls_private_key_pem="client-key",
        deployment_registry="registry.example.test",
        deployment_registry_username="registry-puller",
        deployment_registry_password="registry-password",
        deployment_ingress_domain="preview.example.test",
        deployment_ingress_container="ingress",
        deployment_routing_key="r" * 32,
        deployment_target_max_resources=10,
        deployment_target_max_cpu_millis=8000,
        deployment_target_max_memory_bytes=8_000_000_000,
        deployment_container_runtime="runsc",
    )
    configured = BackendSettings(**settings_values)
    assert configured.deployment_target_id == configured.docker_target_id
    target = create_approved_resource_catalog(configured).targets[configured.docker_target_id]
    assert TargetCapability.POSTGRES_DATABASE in target.capabilities
    assert TargetCapability.CONTAINER_DEPLOYMENT in target.capabilities

    worker_settings = WorkerBackendSettings(**settings_values)
    assert worker_settings.deployment_target_id == worker_settings.docker_target_id

    dedicated_target_settings = WorkerBackendSettings(
        **{
            **settings_values,
            "deployment_target_id": "remote-workload",
            "deployment_docker_url": "https://workload.internal:2376",
        }
    )
    assert (
        dedicated_target_settings.deployment_target_id != dedicated_target_settings.docker_target_id
    )

    with pytest.raises(ValidationError, match="matching target IDs"):
        WorkerBackendSettings(**{**settings_values, "deployment_target_id": "different-workload"})

    shared_database_and_isolated_builder = {
        **settings_values,
        "build_provider_enabled": True,
        "build_target_isolated": True,
        "build_docker_url": "https://builder.internal:2376",
        "build_tls_ca_pem": "builder-ca",
        "build_tls_certificate_pem": "builder-certificate",
        "build_tls_private_key_pem": "builder-key",
        "build_registry": "registry.example.test",
        "build_registry_username": "registry-publisher",
        "build_registry_password": "registry-password",
        "build_target_max_resources": 2,
        "build_target_max_cpu_millis": 2000,
        "build_target_max_memory_bytes": 2_000_000_000,
        "build_target_max_storage_bytes": 10_000_000_000,
    }
    WorkerBackendSettings(**shared_database_and_isolated_builder)

    with pytest.raises(
        ValidationError, match="Build and workload Docker endpoints must be separate"
    ):
        WorkerBackendSettings(
            **{
                **shared_database_and_isolated_builder,
                "deployment_docker_url": "https://builder.internal:2376",
                "deployment_target_id": "remote-workload",
            }
        )

    with pytest.raises(ValidationError, match="same Docker Engine and TLS identity"):
        BackendSettings(
            **{**settings_values, "deployment_docker_url": "https://other.internal:2376"}
        )

    with pytest.raises(ValidationError, match="same Docker Engine and TLS identity"):
        BackendSettings(**{**settings_values, "deployment_tls_private_key_pem": "other-key"})
