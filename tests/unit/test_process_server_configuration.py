import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from hub.application.interfaces.infrastructure import SshPrivateKey
from hub.domain.infrastructure.server import CustomerVps, VpsInspection
from hub.domain.infrastructure.server_configuration import (
    ServerConfigurationOperation,
    ServerConfigurationStatus,
)
from ownlayer_contracts.infrastructure import (
    configure_customer_server,
)
from worker.jobs.servers.configure import (
    ConfigureServerJob,
)
from worker.jobs.servers.contracts import (
    ServerConfigurationCandidate,
    ServerConfigurationError,
    ServerConfigurationExecution,
)

NOW = datetime(2026, 12, 20, tzinfo=UTC)


def _candidate() -> ServerConfigurationCandidate:
    server = CustomerVps.register(
        server_id=uuid4(),
        organization_id=uuid4(),
        name="Worker VPS",
        hostname="vps.example.test",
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
    operation = ServerConfigurationOperation.request(
        operation_id=uuid4(),
        organization_id=server.organization_id,
        server_id=server.id,
        expected_server_version=server.version,
        now=NOW,
        deployment_public_key="ssh-ed25519 YWJj deployment",
    )
    return ServerConfigurationCandidate(operation, NOW, server, b"ciphertext", "key-1")


class Execution(ServerConfigurationExecution):
    def __init__(
        self,
        candidate: ServerConfigurationCandidate,
        *,
        change_server_on_success: bool = False,
    ) -> None:
        self.candidate = candidate
        self.messages = []
        self.change_server_on_success = change_server_on_success

    async def current_time(self):
        return NOW

    async def load(self, operation_id):
        if self.candidate.operation.id != operation_id:
            return None
        return self.candidate

    async def persist(
        self,
        *,
        expected,
        operation,
        expected_server_version=None,
        message=None,
        available_at=None,
    ):
        if (
            self.change_server_on_success
            and operation.status is ServerConfigurationStatus.SUCCEEDED
        ):
            server = self.candidate.server
            assert server is not None
            self.candidate = ServerConfigurationCandidate(
                self.candidate.operation,
                self.candidate.observed_at,
                server.rotate_deployment_credential(),
                self.candidate.credential_ciphertext,
                self.candidate.credential_key_id,
            )
        if self.candidate.operation != expected:
            return False
        if (
            expected_server_version is not None
            and self.candidate.server.version != expected_server_version
        ):
            return False
        self.candidate = ServerConfigurationCandidate(
            operation,
            NOW,
            self.candidate.server,
            self.candidate.credential_ciphertext,
            self.candidate.credential_key_id,
        )
        if message is not None:
            self.messages.append((message, available_at))
        return True

    async def recoverable_ids(self, *, now, limit):
        return (self.candidate.operation.id,)


class Cipher:
    def decrypt(self, **_kwargs):
        return SshPrivateKey("-----BEGIN OPENSSH PRIVATE KEY-----\nkey\n")


class Configurator:
    def __init__(self, failure: bool = False) -> None:
        self.failure = failure

    async def configure(self, _server, _key, *, deployment_public_key):
        assert deployment_public_key == "ssh-ed25519 YWJj deployment"
        if self.failure:
            raise ServerConfigurationError("safe provider error")


def test_process_configuration_persists_success_after_external_provider_call() -> None:
    async def run() -> None:
        execution = Execution(_candidate())
        handler = ConfigureServerJob(execution, Cipher(), Configurator())

        await handler.execute(execution.candidate.operation.id)

        assert execution.candidate.operation.status is ServerConfigurationStatus.SUCCEEDED
        assert execution.messages == []

    asyncio.run(run())


def test_process_configuration_does_not_accept_success_after_server_version_changes() -> None:
    async def run() -> None:
        execution = Execution(_candidate(), change_server_on_success=True)
        handler = ConfigureServerJob(execution, Cipher(), Configurator())

        await handler.execute(execution.candidate.operation.id)

        assert execution.candidate.operation.status is ServerConfigurationStatus.FAILED
        assert execution.candidate.operation.error_code == "server_changed"
        assert execution.candidate.server is not None
        assert (
            execution.candidate.server.version
            > execution.candidate.operation.expected_server_version
        )

    asyncio.run(run())


def test_process_configuration_persists_retry_and_message_together() -> None:
    async def run() -> None:
        execution = Execution(_candidate())
        handler = ConfigureServerJob(
            execution,
            Cipher(),
            Configurator(failure=True),
        )

        await handler.execute(execution.candidate.operation.id)

        operation = execution.candidate.operation
        assert operation.status is ServerConfigurationStatus.PENDING
        assert operation.dispatch_generation == 1
        assert operation.next_attempt_at == NOW + timedelta(seconds=30)
        assert len(execution.messages) == 1
        message, available_at = execution.messages[0]
        assert UUID(message.payload["operation_id"]) == operation.id
        assert (
            message.message_id
            == configure_customer_server(operation.id, operation.dispatch_generation).message_id
        )
        assert available_at == operation.next_attempt_at

    asyncio.run(run())
