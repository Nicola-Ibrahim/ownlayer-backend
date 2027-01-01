import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from backend_core.result import Result
from hub.application.infrastructure.servers.complete_server_verification import (
    CompleteServerVerificationCommand,
    CompleteServerVerificationHandler,
)
from hub.application.infrastructure.servers.get_server_verification_context import (
    GetServerVerificationContextCommand,
    GetServerVerificationContextHandler,
)
from hub.application.shared.errors import HubApplicationError
from hub.contracts import HubFacade
from hub.domain.infrastructure.server import CustomerVps
from hub.domain.infrastructure.server_verification import ServerVerificationOperation
from ownlayer_contracts.infrastructure import (
    SERVER_VERIFY_V2_TOPIC,
    ServerVerificationCommand,
    ServerVerificationContext,
    ServerVerificationContextRequest,
    ServerVerificationOutcome,
    ServerVerificationResultMessage,
    verify_customer_server_v2,
)
from worker.backend_client import BackendClient
from worker.jobs.servers.contracts import (
    VerificationExecution,
    VerificationObservation,
    VerificationServer,
    VpsVerificationError,
)
from worker.jobs.servers.verify import ServerVerificationContextReader, VerifyServerJob
from worker.persistence.server_verification import ServerVerificationExecutionRow
from worker.persistence.server_verification_execution import (
    SQLAlchemyServerVerificationExecution,
)
from worker.settings import WorkerSettings


class _Execution:
    def __init__(
        self,
        *,
        accepted: bool | None = True,
        execution: VerificationExecution | None = None,
        finish_result: bool = True,
    ):
        self.accepted = accepted
        self.current = execution
        self.finish_result = finish_result
        self.finished: list[dict[str, object]] = []

    async def accept(self, operation_id, generation, expected_server_version, deadline_at):
        return self.accepted

    async def claim(self, operation_id, generation):
        return self.current

    async def finish(self, execution, **kwargs):
        self.finished.append(kwargs)
        return self.finish_result

    async def recover_due(self, *, limit=100):
        return 0


class _AsyncUnit:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False


class _Session:
    def __init__(self, row: ServerVerificationExecutionRow) -> None:
        self.row = row
        self.added: list[object] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    def begin(self):
        return _AsyncUnit()

    async def scalar(self, statement):
        return self.row

    def add(self, value):
        self.added.append(value)


class _Sessions:
    def __init__(self, session: _Session) -> None:
        self.session = session

    def __call__(self) -> _Session:
        return self.session


def _worker_execution_row(
    *, status: str, attempts: int, deadline_at: datetime, claim_expired: bool = False
) -> ServerVerificationExecutionRow:
    now = datetime.now(UTC)
    return ServerVerificationExecutionRow(
        operation_id=uuid4(),
        generation=2,
        expected_server_version=7,
        attempts=attempts,
        claim_token=uuid4() if status == "running" else None,
        claim_expires_at=(
            now - timedelta(seconds=1) if claim_expired else now + timedelta(seconds=60)
        )
        if status == "running"
        else None,
        next_attempt_at=now - timedelta(seconds=1),
        deadline_at=deadline_at,
        status=status,
    )


class _Context:
    async def get(self, request: ServerVerificationContextRequest) -> ServerVerificationContext:
        return ServerVerificationContext(
            server_id=uuid4(),
            organization_id=uuid4(),
            expected_server_version=request.expected_server_version,
            hostname="server.example.com",
            port=22,
            username="deploy",
            host_key_fingerprint="SHA256:" + "A" * 43,
            private_key=SecretStr("-----BEGIN OPENSSH PRIVATE KEY-----secret"),
        )


class _Verifier:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.calls = 0

    async def verify(self, server: VerificationServer, private_key):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return VerificationObservation(
            address="8.8.8.8",
            operating_system="Linux",
            distribution="debian",
            os_version="12",
            architecture="x86_64",
            cpu_count=2,
            memory_bytes=1024,
            available_storage_bytes=2048,
            docker_version="Docker 27",
        )


class _Servers:
    def __init__(self, server: CustomerVps) -> None:
        self.server = server

    async def get_for_update(self, *, organization_id, server_id):
        if self.server.organization_id != organization_id or self.server.id != server_id:
            return None
        return self.server, b"ciphertext", "key-v1"

    async def save(self, server, *, expected_version):
        if self.server.version != expected_version:
            return False
        self.server = server
        return True


class _Verifications:
    def __init__(self, operation: ServerVerificationOperation) -> None:
        self.operation = operation

    async def get_for_update(self, operation_id):
        return self.operation if operation_id == self.operation.id else None

    async def save(self, operation):
        self.operation = operation


class _Boundary:
    def __init__(self, failure: Exception | None = None) -> None:
        self.calls = 0
        self.failure = failure

    async def execute_internal(self, command):
        assert isinstance(command, GetServerVerificationContextCommand)
        self.calls += 1
        if self.failure is not None:
            return Result.fail(self.failure)
        return Result.ok(
            ServerVerificationContext(
                server_id=command.operation_id,
                organization_id=uuid4(),
                expected_server_version=command.expected_server_version,
                hostname="server.example.com",
                port=22,
                username="deploy",
                host_key_fingerprint="SHA256:" + "A" * 43,
                private_key=SecretStr("-----BEGIN OPENSSH PRIVATE KEY-----secret"),
            )
        )


class _BoundaryProvider(Provider):
    def __init__(self, boundary: _Boundary) -> None:
        super().__init__()
        self._boundary = boundary

    @provide(scope=Scope.REQUEST, provides=HubFacade)
    def facade(self) -> HubFacade:
        return self._boundary  # type: ignore[return-value]


def _registered_server() -> CustomerVps:
    return CustomerVps.register(
        server_id=uuid4(),
        organization_id=uuid4(),
        name="Verification test server",
        hostname="server.example.com",
        port=22,
        username="deploy",
        host_key_fingerprint="SHA256:" + "A" * 43,
        now=datetime.now(UTC),
    )


def _execution() -> VerificationExecution:
    now = datetime.now(UTC)
    return VerificationExecution(
        operation_id=uuid4(),
        generation=2,
        expected_server_version=7,
        attempts=1,
        status="running",
        next_attempt_at=now,
        deadline_at=now + timedelta(minutes=15),
        claim_token=uuid4(),
        claim_expires_at=now + timedelta(seconds=60),
    )


def test_context_reader_deserializes_serialized_uuids_and_private_key() -> None:
    server_id = uuid4()
    organization_id = uuid4()
    request = ServerVerificationContextRequest(
        operation_id=uuid4(), generation=2, expected_server_version=7
    )
    payload = {
        "server_id": str(server_id),
        "organization_id": str(organization_id),
        "expected_server_version": 7,
        "hostname": "server.example.com",
        "port": 22,
        "username": "deploy",
        "host_key_fingerprint": "SHA256:" + "A" * 43,
        "private_key": "-----BEGIN OPENSSH PRIVATE KEY-----secret",
    }
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, json=payload))
    client = BackendClient("http://backend", SecretStr("x" * 32), transport=transport)
    reader = ServerVerificationContextReader(client)

    context = asyncio.run(reader.get(request))

    assert context.server_id == server_id
    assert context.organization_id == organization_id
    assert context.private_key.get_secret_value() == payload["private_key"]
    asyncio.run(client.aclose())


def test_worker_does_not_report_success_when_execution_claim_was_lost() -> None:
    execution = _execution()
    persistence = _Execution(execution=execution, finish_result=False)
    verifier = _Verifier()
    handler = VerifyServerJob(persistence, _Context(), verifier)  # type: ignore[arg-type]

    result = asyncio.run(
        handler.execute(
            ServerVerificationCommand(
                operation_id=execution.operation_id,
                generation=execution.generation,
                expected_server_version=execution.expected_server_version,
                deadline_at=execution.deadline_at,
            )
        )
    )

    assert result.outcome == "ignored"
    assert persistence.finished[0]["outcome"] == "succeeded"
    assert verifier.calls == 1


def test_v2_verification_returns_pydantic_result_and_persists_observations() -> None:
    execution = _execution()
    persistence = _Execution(execution=execution)
    verifier = _Verifier()
    handler = VerifyServerJob(persistence, _Context(), verifier)  # type: ignore[arg-type]

    result = asyncio.run(
        handler.execute(
            ServerVerificationCommand(
                operation_id=execution.operation_id,
                generation=execution.generation,
                expected_server_version=execution.expected_server_version,
                deadline_at=execution.deadline_at,
            )
        )
    )

    assert result.outcome == "succeeded"
    assert result.attempt == 1
    assert verifier.calls == 1
    assert persistence.finished[0]["outcome"] == "succeeded"
    assert persistence.finished[0]["observations"]["distribution"] == "debian"  # type: ignore[index]


def test_retryable_provider_failure_is_persisted_as_retry() -> None:
    execution = _execution()
    persistence = _Execution(execution=execution)
    handler = VerifyServerJob(
        persistence,
        _Context(),  # type: ignore[arg-type]
        _Verifier(VpsVerificationError("safe provider error")),
    )

    result = asyncio.run(
        handler.execute(
            ServerVerificationCommand(
                operation_id=execution.operation_id,
                generation=execution.generation,
                expected_server_version=execution.expected_server_version,
                deadline_at=execution.deadline_at,
            )
        )
    )

    assert result.outcome == "retry_scheduled"
    assert persistence.finished[0] == {
        "outcome": "retry_scheduled",
        "error_code": "connectivity_failed",
        "observations": None,
    }


def test_conflicting_command_does_not_read_credentials_or_execute_provider() -> None:
    execution = _execution()
    persistence = _Execution(accepted=None)
    verifier = _Verifier()
    handler = VerifyServerJob(persistence, _Context(), verifier)  # type: ignore[arg-type]

    result = asyncio.run(
        handler.execute(
            ServerVerificationCommand(
                operation_id=execution.operation_id,
                generation=execution.generation,
                expected_server_version=execution.expected_server_version + 1,
                deadline_at=execution.deadline_at,
            )
        )
    )

    assert result.outcome == "conflict"
    assert verifier.calls == 0
    assert persistence.finished == []


def test_duplicate_command_without_claim_does_not_execute_provider() -> None:
    execution = _execution()
    persistence = _Execution(accepted=False)
    verifier = _Verifier()
    handler = VerifyServerJob(persistence, _Context(), verifier)  # type: ignore[arg-type]

    result = asyncio.run(
        handler.execute(
            ServerVerificationCommand(
                operation_id=execution.operation_id,
                generation=execution.generation,
                expected_server_version=execution.expected_server_version,
                deadline_at=execution.deadline_at,
            )
        )
    )

    assert result.outcome == "ignored"
    assert verifier.calls == 0
    assert persistence.finished == []


def test_result_contract_allows_deadline_expiry_before_first_attempt() -> None:
    message = ServerVerificationResultMessage(
        operation_id=uuid4(),
        generation=0,
        expected_server_version=0,
        outcome=ServerVerificationOutcome.FAILED,
        attempt=0,
        error_code="deadline_expired",
        occurred_at=datetime.now(UTC),
    )

    assert message.attempt == 0


def test_verification_command_uses_only_the_v2_contract() -> None:
    operation_id = uuid4()
    deadline = datetime.now(UTC) + timedelta(minutes=15)
    message = verify_customer_server_v2(operation_id, 3, 8, deadline)

    assert message.topic == SERVER_VERIFY_V2_TOPIC
    assert message.payload == {
        "operation_id": str(operation_id),
        "generation": 3,
        "expected_server_version": 8,
        "deadline_at": deadline.isoformat().replace("+00:00", "Z"),
    }


def test_backend_applies_matching_success_and_ignores_duplicate_and_late_progress() -> None:
    server = _registered_server()
    operation = ServerVerificationOperation.request(
        operation_id=uuid4(),
        organization_id=server.organization_id,
        server_id=server.id,
        expected_server_version=server.version,
        now=datetime.now(UTC),
    )
    servers = _Servers(server)
    verifications = _Verifications(operation)
    handler = CompleteServerVerificationHandler(servers, verifications)  # type: ignore[arg-type]
    observations = {
        "address": "8.8.8.8",
        "operating_system": "Linux",
        "distribution": "debian",
        "os_version": "12",
        "architecture": "x86_64",
        "cpu_count": 2,
        "memory_bytes": 1024,
        "available_storage_bytes": 2048,
        "docker_version": "Docker 27",
    }
    success = ServerVerificationResultMessage(
        operation_id=operation.id,
        generation=operation.dispatch_generation,
        expected_server_version=server.version,
        outcome=ServerVerificationOutcome.SUCCEEDED,
        attempt=1,
        observations=observations,
        occurred_at=datetime.now(UTC),
    )

    applied = asyncio.run(handler.execute(CompleteServerVerificationCommand(message=success)))
    duplicate = asyncio.run(handler.execute(CompleteServerVerificationCommand(message=success)))
    late_progress = ServerVerificationResultMessage(
        operation_id=operation.id,
        generation=operation.dispatch_generation,
        expected_server_version=server.version,
        outcome=ServerVerificationOutcome.RUNNING,
        attempt=1,
        occurred_at=datetime.now(UTC),
    )
    ignored = asyncio.run(handler.execute(CompleteServerVerificationCommand(message=late_progress)))

    assert applied.applied
    assert verifications.operation.status.value == "succeeded"
    assert servers.server.status.value == "verified"
    assert duplicate.duplicate
    assert not ignored.applied


def test_backend_rejects_conflicting_terminal_result() -> None:
    server = _registered_server()
    operation = ServerVerificationOperation.request(
        operation_id=uuid4(),
        organization_id=server.organization_id,
        server_id=server.id,
        expected_server_version=server.version,
        now=datetime.now(UTC),
    )
    operation = operation.apply_worker_result(
        outcome="failed", attempt=1, now=datetime.now(UTC), error_code="connectivity_failed"
    )
    servers = _Servers(server)
    verifications = _Verifications(operation)
    handler = CompleteServerVerificationHandler(servers, verifications)  # type: ignore[arg-type]
    conflicting = ServerVerificationResultMessage(
        operation_id=operation.id,
        generation=operation.dispatch_generation,
        expected_server_version=operation.expected_server_version,
        outcome=ServerVerificationOutcome.FAILED,
        attempt=1,
        error_code="different_failure",
        occurred_at=datetime.now(UTC),
    )

    result = asyncio.run(handler.execute(CompleteServerVerificationCommand(message=conflicting)))

    assert not result.applied
    assert not result.duplicate
    assert verifications.operation.error_code == "connectivity_failed"


def test_backend_ignores_out_of_order_running_result_for_completed_attempt() -> None:
    server = _registered_server()
    operation = ServerVerificationOperation.request(
        operation_id=uuid4(),
        organization_id=server.organization_id,
        server_id=server.id,
        expected_server_version=server.version,
        now=datetime.now(UTC),
    )
    retried = operation.apply_worker_result(
        outcome="retry_scheduled",
        attempt=1,
        now=datetime.now(UTC),
        error_code="connectivity_failed",
    )

    stale_running = retried.apply_worker_result(outcome="running", attempt=1, now=datetime.now(UTC))
    next_attempt = retried.apply_worker_result(outcome="running", attempt=2, now=datetime.now(UTC))

    assert stale_running.status.value == "pending"
    assert stale_running.error_code == "connectivity_failed"
    assert next_attempt.status.value == "running"
    assert next_attempt.attempts == 2
    assert next_attempt.error_code is None


def test_backend_rejects_result_when_server_changed_during_execution() -> None:
    server = _registered_server()
    operation = ServerVerificationOperation.request(
        operation_id=uuid4(),
        organization_id=server.organization_id,
        server_id=server.id,
        expected_server_version=server.version,
        now=datetime.now(UTC),
    )
    servers = _Servers(replace(server, version=server.version + 1))
    verifications = _Verifications(operation)
    handler = CompleteServerVerificationHandler(servers, verifications)  # type: ignore[arg-type]
    result_message = ServerVerificationResultMessage(
        operation_id=operation.id,
        generation=operation.dispatch_generation,
        expected_server_version=operation.expected_server_version,
        outcome=ServerVerificationOutcome.SUCCEEDED,
        attempt=1,
        observations={
            "address": "8.8.8.8",
            "operating_system": "Linux",
            "distribution": "debian",
            "os_version": "12",
            "architecture": "x86_64",
            "cpu_count": 2,
            "memory_bytes": 1024,
            "available_storage_bytes": 2048,
            "docker_version": None,
        },
        occurred_at=datetime.now(UTC),
    )

    result = asyncio.run(handler.execute(CompleteServerVerificationCommand(message=result_message)))

    assert not result.applied
    assert not result.duplicate
    assert verifications.operation.status.value == "pending"


def test_backend_ignores_result_after_cancellation() -> None:
    server = _registered_server()
    operation = ServerVerificationOperation.request(
        operation_id=uuid4(),
        organization_id=server.organization_id,
        server_id=server.id,
        expected_server_version=server.version,
        now=datetime.now(UTC),
    ).cancel(now=datetime.now(UTC))
    servers = _Servers(server)
    verifications = _Verifications(operation)
    handler = CompleteServerVerificationHandler(servers, verifications)  # type: ignore[arg-type]
    result_message = ServerVerificationResultMessage(
        operation_id=operation.id,
        generation=operation.dispatch_generation,
        expected_server_version=operation.expected_server_version,
        outcome=ServerVerificationOutcome.FAILED,
        attempt=1,
        error_code="connectivity_failed",
        occurred_at=datetime.now(UTC),
    )

    result = asyncio.run(handler.execute(CompleteServerVerificationCommand(message=result_message)))

    assert not result.applied
    assert not result.duplicate
    assert verifications.operation.status.value == "cancelled"


def test_revoked_credential_is_rejected_before_context_is_returned() -> None:
    server = _registered_server()
    operation = ServerVerificationOperation.request(
        operation_id=uuid4(),
        organization_id=server.organization_id,
        server_id=server.id,
        expected_server_version=server.version,
        now=datetime.now(UTC),
    )

    class RevokedServers(_Servers):
        async def get_for_update(self, *, organization_id, server_id):
            return self.server, None, None

    class Cipher:
        def decrypt(self, **kwargs):
            raise AssertionError("revoked credentials must not be decrypted")

    handler = GetServerVerificationContextHandler(
        RevokedServers(server),
        _Verifications(operation),
        Cipher(),  # type: ignore[arg-type]
    )

    try:
        asyncio.run(
            handler.execute(
                GetServerVerificationContextCommand(
                    operation_id=operation.id,
                    generation=operation.dispatch_generation,
                    expected_server_version=operation.expected_server_version,
                )
            )
        )
    except HubApplicationError as error:
        assert error.code == "credentials_unavailable"
    else:
        raise AssertionError("revoked credentials must reject execution context access")


def test_stale_and_cancelled_context_requests_are_rejected() -> None:
    server = _registered_server()
    pending = ServerVerificationOperation.request(
        operation_id=uuid4(),
        organization_id=server.organization_id,
        server_id=server.id,
        expected_server_version=server.version,
        now=datetime.now(UTC),
    )
    cancelled = pending.cancel(now=datetime.now(UTC))
    expired = ServerVerificationOperation.request(
        operation_id=uuid4(),
        organization_id=server.organization_id,
        server_id=server.id,
        expected_server_version=server.version,
        now=datetime.now(UTC) - timedelta(days=1),
    )

    class NeverDecrypt:
        def decrypt(self, **kwargs):
            raise AssertionError("invalid execution requests must not decrypt credentials")

    for operation, generation in (
        (cancelled, cancelled.dispatch_generation),
        (pending, pending.dispatch_generation + 1),
        (expired, expired.dispatch_generation),
    ):
        handler = GetServerVerificationContextHandler(
            _Servers(server),
            _Verifications(operation),
            NeverDecrypt(),  # type: ignore[arg-type]
        )
        try:
            asyncio.run(
                handler.execute(
                    GetServerVerificationContextCommand(
                        operation_id=operation.id,
                        generation=generation,
                        expected_server_version=operation.expected_server_version,
                    )
                )
            )
        except HubApplicationError as error:
            assert error.code == "verification_obsolete"
        else:
            raise AssertionError("stale or cancelled execution context must be rejected")


def test_server_runtime_requires_https_for_backend_context() -> None:
    try:
        WorkerSettings(
            server_verification_enabled=True,
            customer_server_execution_enabled=True,
            environment="server",
            backend_internal_url="http://internal-api:8081",
            backend_internal_token=SecretStr("x" * 32),
        )
    except ValueError as error:
        assert "must use HTTPS" in str(error)
    else:
        raise AssertionError("non-development context transport must require HTTPS")


def test_worker_reclaims_expired_claim_with_a_new_fenced_attempt() -> None:
    now = datetime.now(UTC)
    row = _worker_execution_row(
        status="running", attempts=1, deadline_at=now + timedelta(minutes=5), claim_expired=True
    )
    old_claim = row.claim_token
    session = _Session(row)
    execution = SQLAlchemyServerVerificationExecution(_Sessions(session))  # type: ignore[arg-type]

    claimed = asyncio.run(execution.claim(row.operation_id, row.generation))

    assert claimed is not None
    assert claimed.attempts == 2
    assert claimed.claim_token != old_claim
    assert row.status == "running"
    assert len(session.added) == 1


def test_worker_recovery_rearms_durable_verification_messages(monkeypatch) -> None:
    import worker.persistence.server_verification_execution as persistence

    now = datetime.now(UTC)
    pending = _worker_execution_row(
        status="pending", attempts=1, deadline_at=now + timedelta(minutes=5)
    )
    expired = _worker_execution_row(
        status="running",
        attempts=2,
        deadline_at=now + timedelta(minutes=5),
        claim_expired=True,
    )

    class Rows:
        def all(self):
            return [pending, expired]

    class RecoverySession(_Session):
        async def scalars(self, statement):
            self.statement = statement
            return Rows()

    session = RecoverySession(pending)
    calls = []

    async def enqueue(_session, topic, payload, message_id, **kwargs):
        calls.append((topic, payload, message_id, kwargs))
        return len(calls) == 1

    monkeypatch.setattr(persistence, "enqueue_or_rearm_outbox_message", enqueue)
    execution = SQLAlchemyServerVerificationExecution(_Sessions(session))  # type: ignore[arg-type]

    recovered = asyncio.run(execution.recover_due())

    assert recovered == 1
    assert len(calls) == 2
    assert all(call[0] == SERVER_VERIFY_V2_TOPIC for call in calls)
    assert {call[1]["operation_id"] for call in calls} == {
        str(pending.operation_id),
        str(expired.operation_id),
    }
    assert all(call[3]["cooldown"] == timedelta(minutes=5) for call in calls)


def test_worker_expiry_before_first_attempt_publishes_valid_terminal_result() -> None:
    row = _worker_execution_row(
        status="pending", attempts=0, deadline_at=datetime.now(UTC) - timedelta(seconds=1)
    )
    session = _Session(row)
    execution = SQLAlchemyServerVerificationExecution(_Sessions(session))  # type: ignore[arg-type]

    claimed = asyncio.run(execution.claim(row.operation_id, row.generation))

    assert claimed is None
    assert row.status == "failed"
    result = ServerVerificationResultMessage.model_validate_json(
        json.dumps(session.added[0].payload)
    )
    assert result.attempt == 0
    assert result.error_code == "deadline_expired"


def test_worker_recovery_does_not_expire_an_active_final_attempt() -> None:
    row = _worker_execution_row(
        status="running", attempts=3, deadline_at=datetime.now(UTC) - timedelta(seconds=1)
    )
    session = _Session(row)
    execution = SQLAlchemyServerVerificationExecution(_Sessions(session))  # type: ignore[arg-type]

    claimed = asyncio.run(execution.claim(row.operation_id, row.generation))

    assert claimed is None
    assert row.status == "running"
    assert row.claim_token is not None
    assert session.added == []


def test_worker_finish_rejects_an_expired_claim() -> None:
    row = _worker_execution_row(
        status="running", attempts=1, deadline_at=datetime.now(UTC) + timedelta(minutes=5)
    )
    assert row.claim_token is not None
    row.claim_expires_at = datetime.now(UTC) - timedelta(seconds=1)
    session = _Session(row)
    execution = SQLAlchemyServerVerificationExecution(_Sessions(session))  # type: ignore[arg-type]
    claim = VerificationExecution(
        operation_id=row.operation_id,
        generation=row.generation,
        expected_server_version=row.expected_server_version,
        attempts=row.attempts,
        status=row.status,
        next_attempt_at=row.next_attempt_at,
        deadline_at=row.deadline_at,
        claim_token=row.claim_token,
        claim_expires_at=row.claim_expires_at,
    )

    finished = asyncio.run(execution.finish(claim, outcome="succeeded"))

    assert not finished
    assert row.status == "running"
    assert session.added == []


def test_worker_retry_result_is_published_immediately_but_execution_waits() -> None:
    row = _worker_execution_row(
        status="running", attempts=1, deadline_at=datetime.now(UTC) + timedelta(minutes=5)
    )
    session = _Session(row)
    execution = SQLAlchemyServerVerificationExecution(_Sessions(session))  # type: ignore[arg-type]
    claim = VerificationExecution(
        operation_id=row.operation_id,
        generation=row.generation,
        expected_server_version=row.expected_server_version,
        attempts=row.attempts,
        status=row.status,
        next_attempt_at=row.next_attempt_at,
        deadline_at=row.deadline_at,
        claim_token=row.claim_token,
        claim_expires_at=row.claim_expires_at,
    )

    finished = asyncio.run(
        execution.finish(claim, outcome="retry_scheduled", error_code="connectivity_failed")
    )

    assert finished
    assert row.status == "pending"
    assert row.next_attempt_at > datetime.now(UTC)
    assert len(session.added) == 1
    result = ServerVerificationResultMessage.model_validate_json(
        json.dumps(session.added[0].payload)
    )
    assert result.outcome is ServerVerificationOutcome.RETRY_SCHEDULED
    assert session.added[0].available_at < row.next_attempt_at


def test_worker_retry_exhaustion_publishes_final_failure() -> None:
    row = _worker_execution_row(
        status="running", attempts=3, deadline_at=datetime.now(UTC) + timedelta(minutes=5)
    )
    session = _Session(row)
    execution = SQLAlchemyServerVerificationExecution(_Sessions(session))  # type: ignore[arg-type]
    claim = VerificationExecution(
        operation_id=row.operation_id,
        generation=row.generation,
        expected_server_version=row.expected_server_version,
        attempts=row.attempts,
        status=row.status,
        next_attempt_at=row.next_attempt_at,
        deadline_at=row.deadline_at,
        claim_token=row.claim_token,
        claim_expires_at=row.claim_expires_at,
    )

    finished = asyncio.run(
        execution.finish(claim, outcome="retry_scheduled", error_code="connectivity_failed")
    )

    assert finished
    assert row.status == "failed"
    result = ServerVerificationResultMessage.model_validate_json(
        json.dumps(session.added[0].payload)
    )
    assert result.outcome is ServerVerificationOutcome.FAILED
    assert result.attempt == 3


def test_internal_context_endpoint_authenticates_worker_and_hides_credentials(
    monkeypatch,
) -> None:
    from api.internal.server_verification import router

    service_token = "test-service-token-with-more-than-32-chars"
    monkeypatch.setenv("BACKEND_WORKER_EXECUTION_TOKEN", service_token)
    monkeypatch.setenv("BACKEND_SERVER_VERIFICATION_EXECUTION_ENABLED", "true")
    boundary = _Boundary()
    container = make_async_container(_BoundaryProvider(boundary))
    app = FastAPI()
    app.include_router(router)
    setup_dishka(container, app)
    payload = {
        "operation_id": str(uuid4()),
        "generation": 1,
        "expected_server_version": 3,
    }
    try:
        with TestClient(app) as client:
            unauthorized = client.post("/internal/server-verifications/context", json=payload)
            invalid_token = client.post(
                "/internal/server-verifications/context",
                json=payload,
                headers={"Authorization": "Bearer invalid-worker-token"},
            )
            authorized = client.post(
                "/internal/server-verifications/context",
                json=payload,
                headers={"Authorization": f"Bearer {service_token}"},
            )
        assert unauthorized.status_code == 401, unauthorized.text
        assert invalid_token.status_code == 401, invalid_token.text
        assert boundary.calls == 1
        assert authorized.status_code == 200
        assert authorized.headers["cache-control"] == "no-store"
        assert authorized.headers["pragma"] == "no-cache"
        assert authorized.json()["private_key"] == "-----BEGIN OPENSSH PRIVATE KEY-----secret"
    finally:
        asyncio.run(container.close())


def test_internal_context_temporary_failures_are_retryable(monkeypatch) -> None:
    from api.internal.server_verification import router

    service_token = "test-service-token-with-more-than-32-chars"
    monkeypatch.setenv("BACKEND_WORKER_EXECUTION_TOKEN", service_token)
    monkeypatch.setenv("BACKEND_SERVER_VERIFICATION_EXECUTION_ENABLED", "true")
    boundary = _Boundary(
        HubApplicationError("credential_store_unavailable", "Unavailable", kind="unavailable")
    )
    container = make_async_container(_BoundaryProvider(boundary))
    app = FastAPI()
    app.include_router(router)
    setup_dishka(container, app)
    try:
        with TestClient(app) as client:
            response = client.post(
                "/internal/server-verifications/context",
                json={
                    "operation_id": str(uuid4()),
                    "generation": 1,
                    "expected_server_version": 3,
                },
                headers={"Authorization": f"Bearer {service_token}"},
            )
        assert response.status_code == 503
        assert response.headers["cache-control"] == "no-store"
    finally:
        asyncio.run(container.close())


def test_worker_execution_modules_do_not_import_hub_or_identity_implementations() -> None:
    root = Path(__file__).parents[2] / "worker/src/worker"
    paths = (
        root / "jobs/servers/verify.py",
        root / "persistence/server_verification.py",
        root / "persistence/server_verification_execution.py",
        root / "providers/ansible/openssh.py",
    )
    source = "\n".join(path.read_text() for path in paths)
    assert "hub.domain" not in source
    assert "hub.infra" not in source
    assert "identity." not in source
