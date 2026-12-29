import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from hub.application.interfaces.infrastructure import SshPrivateKey
from hub.domain.infrastructure.server import CustomerVps, VpsInspection
from hub.domain.infrastructure.server_verification import (
    ServerVerificationOperation,
    ServerVerificationStatus,
)
from hub.messages.infrastructure import verify_customer_server
from worker.jobs.servers.legacy_contracts import (
    ServerVerificationCandidate,
    ServerVerificationExecution,
    VpsVerificationError,
)
from worker.jobs.servers.verify_legacy import (
    VerifyServerJob,
)

NOW = datetime(2026, 12, 20, tzinfo=UTC)
INSPECTION = VpsInspection(
    address="1.1.1.1",
    operating_system="Linux",
    distribution="ubuntu",
    os_version="24.04",
    architecture="x86_64",
    cpu_count=2,
    memory_bytes=1024,
    available_storage_bytes=2048,
    docker_version=None,
)


def _candidate() -> ServerVerificationCandidate:
    server = CustomerVps.register(
        server_id=uuid4(),
        organization_id=uuid4(),
        name="Worker VPS",
        hostname="vps.example.test",
        port=22,
        username="devops",
        host_key_fingerprint="SHA256:" + "A" * 43,
        now=NOW,
    )
    operation = ServerVerificationOperation.request(
        operation_id=uuid4(),
        organization_id=server.organization_id,
        server_id=server.id,
        expected_server_version=server.version,
        now=NOW,
    )
    return ServerVerificationCandidate(operation, NOW, server, b"ciphertext", "key-1")


class Execution(ServerVerificationExecution):
    def __init__(self, candidate: ServerVerificationCandidate) -> None:
        self.candidate = candidate
        self.messages = []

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
        server=None,
        message=None,
        available_at=None,
    ):
        if self.candidate.operation != expected:
            return False
        if (
            expected_server_version is not None
            and self.candidate.server is not None
            and self.candidate.server.version != expected_server_version
        ):
            return False
        if server is not None:
            if self.candidate.server is None:
                return False
            if self.candidate.server.version != expected_server_version:
                return False
        self.candidate = ServerVerificationCandidate(
            operation,
            NOW,
            server if server is not None else self.candidate.server,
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


class Verifier:
    def __init__(self, failure: bool = False) -> None:
        self.failure = failure

    async def verify(self, _server, _private_key):
        if self.failure:
            raise VpsVerificationError("connection failed")
        return INSPECTION


def test_process_verification_persists_domain_success_after_provider_call() -> None:
    async def run() -> None:
        execution = Execution(_candidate())
        handler = VerifyServerJob(execution, Cipher(), Verifier())

        await handler.execute(execution.candidate.operation.id)

        assert execution.candidate.operation.status is ServerVerificationStatus.SUCCEEDED
        assert execution.candidate.server is not None
        assert execution.candidate.server.status.value == "verified"
        assert execution.candidate.server.inspection == INSPECTION
        assert execution.messages == []

    asyncio.run(run())


def test_process_verification_persists_retry_and_outbox_message_atomically() -> None:
    async def run() -> None:
        execution = Execution(_candidate())
        handler = VerifyServerJob(execution, Cipher(), Verifier(failure=True))

        await handler.execute(execution.candidate.operation.id)

        operation = execution.candidate.operation
        assert operation.status is ServerVerificationStatus.PENDING
        assert operation.dispatch_generation == 1
        assert operation.next_attempt_at == NOW + timedelta(seconds=30)
        assert len(execution.messages) == 1
        message, available_at = execution.messages[0]
        assert UUID(message.payload["operation_id"]) == operation.id
        assert (
            message.message_id
            == verify_customer_server(operation.id, operation.dispatch_generation).message_id
        )
        assert available_at == operation.next_attempt_at

    asyncio.run(run())
