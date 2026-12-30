import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from cryptography.fernet import Fernet

from hub.application.infrastructure.servers.request_server_configuration import (
    RequestServerConfigurationCommand,
    RequestServerConfigurationHandler,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import DomainError
from hub.domain.infrastructure.server import CustomerVps, VpsInspection
from hub.domain.infrastructure.server_configuration import (
    ServerConfigurationOperation,
    ServerConfigurationStatus,
)
from hub.infra.security.server_credentials import (
    Ed25519DeploymentKeyGenerator,
    FernetServerCredentialCipher,
)

NOW = datetime(2026, 12, 13, tzinfo=UTC)


def operation() -> ServerConfigurationOperation:
    return ServerConfigurationOperation.request(
        operation_id=uuid4(),
        organization_id=uuid4(),
        server_id=uuid4(),
        expected_server_version=2,
        now=NOW,
    )


def test_server_configuration_operation_applies_worker_retry_and_success_results() -> None:
    requested = operation()
    retried = requested.apply_worker_result(
        generation=requested.dispatch_generation,
        expected_server_version=requested.expected_server_version,
        attempt=1,
        outcome="retry_scheduled",
        error_code="ansible_failed",
        now=NOW + timedelta(seconds=1),
    )
    assert retried.status is ServerConfigurationStatus.PENDING
    assert retried.attempts == 1
    assert retried.next_attempt_at == NOW + timedelta(seconds=31)

    succeeded = retried.apply_worker_result(
        generation=retried.dispatch_generation,
        expected_server_version=retried.expected_server_version,
        attempt=2,
        outcome="succeeded",
        error_code=None,
        now=NOW + timedelta(seconds=32),
    )
    assert succeeded.status is ServerConfigurationStatus.SUCCEEDED


def test_server_configuration_operation_rejects_stale_worker_generation() -> None:
    requested = operation()
    rearmed = replace(requested, dispatch_generation=requested.dispatch_generation + 1)
    with pytest.raises(DomainError, match="stale or invalid"):
        rearmed.apply_worker_result(
            generation=requested.dispatch_generation,
            expected_server_version=requested.expected_server_version,
            attempt=1,
            outcome="succeeded",
            error_code=None,
            now=NOW + timedelta(seconds=2),
        )


def test_server_configuration_operation_cancels_and_expires_durably() -> None:
    requested = operation()
    cancelled = requested.cancel(now=NOW + timedelta(seconds=1))
    assert cancelled.status is ServerConfigurationStatus.CANCELLED
    assert cancelled.completed_at == NOW + timedelta(seconds=1)

    expired = requested.apply_worker_result(
        generation=requested.dispatch_generation,
        expected_server_version=requested.expected_server_version,
        attempt=1,
        outcome="retry_scheduled",
        error_code="ansible_failed",
        now=NOW + timedelta(hours=2),
    )
    assert expired.status is ServerConfigurationStatus.FAILED
    assert expired.error_code == "deadline_expired"


def test_configure_server_handler_requires_verified_target_and_schedules_operation() -> None:
    class Servers:
        def __init__(self):
            self.saved_deployment_credential = None

        async def get_for_update(self, *, organization_id, server_id):
            assert organization_id == server.organization_id
            assert server_id == server.id
            return server, b"ciphertext", "key-1"

        async def save_deployment_credential(
            self, updated_server, *, ciphertext, key_id, expected_version
        ):
            assert expected_version == server.version
            assert updated_server.version == server.version + 1
            self.saved_deployment_credential = (ciphertext, key_id)
            return True

    class Configurations:
        def __init__(self):
            self.operation = None

        async def get_active(self, *, organization_id, server_id):
            return self.operation

        async def get_latest(self, *, organization_id, server_id):
            return None

        async def add(self, operation):
            self.operation = operation
            return True

    class Scheduler:
        def __init__(self):
            self.scheduled = []

        async def schedule(self, message, *, available_at=None):
            self.scheduled.append((UUID(message.payload["operation_id"]), available_at))

    server = CustomerVps.register(
        server_id=uuid4(),
        organization_id=uuid4(),
        name="Development",
        hostname="vps.example.com",
        port=22,
        username="devops",
        host_key_fingerprint="SHA256:" + "A" * 43,
        now=NOW,
    ).confirm_verification(
        inspection=VpsInspection(
            address="1.1.1.1",
            operating_system="Linux",
            distribution="ubuntu",
            os_version="24.04",
            architecture="x86_64",
            cpu_count=2,
            memory_bytes=1024,
            available_storage_bytes=2048,
            docker_version=None,
        ),
        now=NOW,
    )
    configurations = Configurations()
    scheduler = Scheduler()
    servers = Servers()
    cipher = FernetServerCredentialCipher(Fernet.generate_key().decode(), "key-1")
    handler = RequestServerConfigurationHandler(
        servers, configurations, scheduler, cipher, Ed25519DeploymentKeyGenerator()
    )

    result = asyncio.run(
        handler.execute(
            RequestServerConfigurationCommand(
                organization_id=server.organization_id, server_id=server.id
            )
        )
    )

    assert result.status is ServerConfigurationStatus.PENDING
    assert configurations.operation is not None
    assert configurations.operation.deployment_public_key.startswith("ssh-ed25519 ")
    assert configurations.operation.expected_server_version == server.version + 1
    assert servers.saved_deployment_credential is not None
    ciphertext, key_id = servers.saved_deployment_credential
    assert cipher.decrypt(
        server_id=server.id,
        organization_id=server.organization_id,
        ciphertext=ciphertext,
        key_id=key_id,
    ).value.startswith("-----BEGIN OPENSSH PRIVATE KEY-----")
    assert scheduler.scheduled == [(result.operation_id, configurations.operation.next_attempt_at)]


def test_configure_server_rejects_disabled_capability_before_loading_server() -> None:
    class UnavailableRepository:
        def __getattr__(self, _name):
            raise AssertionError("disabled server execution must not access persistence")

    handler = RequestServerConfigurationHandler(
        UnavailableRepository(),  # type: ignore[arg-type]
        UnavailableRepository(),  # type: ignore[arg-type]
        UnavailableRepository(),  # type: ignore[arg-type]
        None,
        Ed25519DeploymentKeyGenerator(),
    )

    with pytest.raises(HubApplicationError, match="not enabled"):
        asyncio.run(
            handler.execute(
                RequestServerConfigurationCommand(organization_id=uuid4(), server_id=uuid4())
            )
        )


def test_configure_server_is_idempotent_after_a_successful_runtime_install() -> None:
    verified_server = CustomerVps.register(
        server_id=uuid4(),
        organization_id=uuid4(),
        name="Development",
        hostname="vps.example.com",
        port=22,
        username="devops",
        host_key_fingerprint="SHA256:" + "A" * 43,
        now=NOW,
    ).confirm_verification(
        inspection=VpsInspection(
            address="1.1.1.1",
            operating_system="Linux",
            distribution="ubuntu",
            os_version="24.04",
            architecture="x86_64",
            cpu_count=2,
            memory_bytes=1024,
            available_storage_bytes=2048,
            docker_version="Docker 27.0",
        ),
        now=NOW,
    )
    pending = operation()
    succeeded = pending.apply_worker_result(
        generation=pending.dispatch_generation,
        expected_server_version=pending.expected_server_version,
        attempt=1,
        outcome="succeeded",
        error_code=None,
        now=NOW + timedelta(seconds=1),
    )

    class Servers:
        async def get_for_update(self, *, organization_id, server_id):
            assert organization_id == verified_server.organization_id
            assert server_id == verified_server.id
            return verified_server, b"protected", "key-1"

    class Configurations:
        async def get_active(self, *, organization_id, server_id):
            return None

        async def get_latest(self, *, organization_id, server_id):
            return succeeded

        async def add(self, operation):
            raise AssertionError("Successful runtime configuration must not be repeated")

    class Scheduler:
        async def schedule(self, message, *, available_at=None):
            raise AssertionError("Successful runtime configuration must not be rescheduled")

    handler = RequestServerConfigurationHandler(
        Servers(),
        Configurations(),
        Scheduler(),
        FernetServerCredentialCipher(Fernet.generate_key().decode(), "key-1"),
        Ed25519DeploymentKeyGenerator(),
    )

    result = asyncio.run(
        handler.execute(
            RequestServerConfigurationCommand(
                organization_id=verified_server.organization_id,
                server_id=verified_server.id,
            )
        )
    )

    assert result.operation_id == succeeded.id
    assert result.status is ServerConfigurationStatus.SUCCEEDED


def test_configure_server_handler_rejects_unverified_vps_without_scheduling() -> None:
    server = CustomerVps.register(
        server_id=uuid4(),
        organization_id=uuid4(),
        name="Development",
        hostname="vps.example.com",
        port=22,
        username="devops",
        host_key_fingerprint="SHA256:" + "A" * 43,
        now=NOW,
    )

    class Servers:
        async def get_for_update(self, *, organization_id, server_id):
            return server, b"ciphertext", "key-1"

    class Configurations:
        async def get_active(self, *, organization_id, server_id):
            raise AssertionError("Unverified VPS must be rejected before operation lookup")

    class Scheduler:
        async def schedule(self, message, *, available_at=None):
            raise AssertionError("Unverified VPS must not schedule work")

    handler = RequestServerConfigurationHandler(
        Servers(),
        Configurations(),
        Scheduler(),
        FernetServerCredentialCipher(Fernet.generate_key().decode(), "key-1"),
        Ed25519DeploymentKeyGenerator(),
    )
    with pytest.raises(HubApplicationError, match="Verify the server"):
        asyncio.run(
            handler.execute(
                RequestServerConfigurationCommand(
                    organization_id=server.organization_id,
                    server_id=server.id,
                )
            )
        )
