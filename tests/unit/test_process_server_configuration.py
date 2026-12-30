import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from pydantic import SecretStr

from ownlayer_contracts.infrastructure import (
    ServerConfigurationCommand,
    ServerConfigurationContext,
)
from worker.jobs.servers.configure import ConfigureServerJob
from worker.jobs.servers.contracts import (
    InfrastructureClaim,
    ServerConfigurationError,
)

NOW = datetime(2026, 12, 20, tzinfo=UTC)


def command() -> ServerConfigurationCommand:
    return ServerConfigurationCommand(
        operation_id=uuid4(),
        generation=3,
        expected_server_version=8,
        deadline_at=NOW + timedelta(hours=2),
    )


def context(value: ServerConfigurationCommand) -> ServerConfigurationContext:
    return ServerConfigurationContext(
        operation_id=value.operation_id,
        generation=value.generation,
        expected_server_version=value.expected_server_version,
        server_id=uuid4(),
        organization_id=uuid4(),
        hostname="vps.example.test",
        port=22,
        username="devops",
        host_key_fingerprint="SHA256:" + "A" * 43,
        management_private_key=SecretStr("-----BEGIN OPENSSH PRIVATE KEY-----\nkey\n"),
        deployment_public_key="ssh-ed25519 YWJj deployment",
    )


class Execution:
    def __init__(self, *, finish_result: bool = True, accepted: bool | None = True) -> None:
        self.finish_result = finish_result
        self.accepted = accepted
        self.claim_value = InfrastructureClaim(
            operation_id=uuid4(),
            generation=3,
            expected_version=8,
            attempt=1,
            stage="configure",
            deadline_at=NOW + timedelta(hours=2),
            claim_token=uuid4(),
            claim_expires_at=NOW + timedelta(minutes=35),
        )
        self.finished: list[tuple[str, str | None]] = []

    async def accept(self, _command):
        return self.accepted

    async def claim(self, command):
        if command.operation_id != self.claim_value.operation_id:
            self.claim_value = InfrastructureClaim(
                operation_id=command.operation_id,
                generation=command.generation,
                expected_version=command.expected_server_version,
                attempt=1,
                stage="configure",
                deadline_at=command.deadline_at,
                claim_token=uuid4(),
                claim_expires_at=NOW + timedelta(minutes=35),
            )
        return self.claim_value

    async def finish(self, claim, *, outcome, error_code=None):
        assert claim.claim_token == self.claim_value.claim_token
        self.finished.append((outcome, error_code))
        return self.finish_result

    async def recover_due(self, *, limit=100):
        return 0


class ContextReader:
    def __init__(self, result: ServerConfigurationContext | None = None) -> None:
        self.result = result

    async def get(self, value):
        return self.result or context(value)


class Configurator:
    def __init__(self, failure: bool = False) -> None:
        self.failure = failure
        self.calls = 0

    async def configure(self, _server, _key, *, deployment_public_key):
        self.calls += 1
        assert deployment_public_key == "ssh-ed25519 YWJj deployment"
        if self.failure:
            raise ServerConfigurationError("safe provider error")


def test_process_configuration_emits_success_only_after_current_claim_finishes() -> None:
    async def run() -> None:
        current = command()
        execution = Execution()
        configurator = Configurator()
        result = await ConfigureServerJob(execution, ContextReader(), configurator).execute(current)

        assert result.outcome == "succeeded"
        assert result.attempt == 1
        assert execution.finished == [("succeeded", None)]
        assert configurator.calls == 1

    asyncio.run(run())


def test_expired_claim_cannot_persist_successful_configuration() -> None:
    async def run() -> None:
        current = command()
        execution = Execution(finish_result=False)
        result = await ConfigureServerJob(execution, ContextReader(), Configurator()).execute(
            current
        )

        assert result.outcome == "ignored"
        assert execution.finished == [("succeeded", None)]

    asyncio.run(run())


def test_configuration_failure_is_reported_as_retryable_worker_outcome() -> None:
    async def run() -> None:
        execution = Execution()
        result = await ConfigureServerJob(
            execution, ContextReader(), Configurator(failure=True)
        ).execute(command())

        assert result.outcome == "retry_scheduled"
        assert execution.finished == [("retry_scheduled", "configuration_failed")]

    asyncio.run(run())


def test_stale_configuration_command_is_not_claimed_or_executed() -> None:
    async def run() -> None:
        execution = Execution(accepted=None)
        configurator = Configurator()
        result = await ConfigureServerJob(execution, ContextReader(), configurator).execute(
            command()
        )

        assert result.outcome == "conflict"
        assert configurator.calls == 0
        assert execution.finished == []

    asyncio.run(run())


def test_duplicate_configuration_delivery_does_not_repeat_completed_execution() -> None:
    class DuplicateExecution(Execution):
        async def accept(self, _command):
            return False

        async def claim(self, _command):
            return None

    async def run() -> None:
        execution = DuplicateExecution()
        configurator = Configurator()
        result = await ConfigureServerJob(execution, ContextReader(), configurator).execute(
            command()
        )

        assert result.accepted is False
        assert result.outcome == "ignored"
        assert configurator.calls == 0
        assert execution.finished == []

    asyncio.run(run())
