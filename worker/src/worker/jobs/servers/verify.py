"""Execute a fenced server verification without importing Hub business state."""

from pydantic import BaseModel, ConfigDict

from ownlayer_contracts.infrastructure import (
    ServerVerificationCommand,
    ServerVerificationContext,
)
from worker.jobs.servers.contracts import (
    ServerVerificationExecution,
    VerificationServer,
    VpsVerificationError,
    VpsVerificationProvider,
    WorkerPrivateKey,
)
from worker.persistence.execution_contexts import (
    SQLAlchemyWorkerExecutionContexts,
    WorkerExecutionContextUnavailable,
)


class VerifyServerResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    accepted: bool
    outcome: str
    attempt: int


class ServerVerificationContextReader:
    def __init__(self, contexts: SQLAlchemyWorkerExecutionContexts) -> None:
        self._contexts = contexts

    async def get(self, command: ServerVerificationCommand) -> ServerVerificationContext:
        return await self._contexts.server_verification(command)


class VerifyServerJob:
    def __init__(
        self,
        execution: ServerVerificationExecution,
        context_reader: ServerVerificationContextReader,
        verifier: VpsVerificationProvider,
    ) -> None:
        self._execution = execution
        self._context = context_reader
        self._verifier = verifier

    async def execute(self, command: ServerVerificationCommand) -> VerifyServerResult:
        accepted = await self._execution.accept(
            command.operation_id,
            command.generation,
            command.expected_server_version,
            command.deadline_at,
        )
        if accepted is None:
            return VerifyServerResult(accepted=False, outcome="conflict", attempt=0)
        execution = await self._execution.claim(command.operation_id, command.generation)
        if execution is None:
            return VerifyServerResult(accepted=accepted, outcome="ignored", attempt=0)

        async def finish(
            outcome: str,
            *,
            error_code: str | None = None,
            observations: dict[str, object] | None = None,
        ) -> VerifyServerResult:
            persisted = await self._execution.finish(
                execution,
                outcome=outcome,
                error_code=error_code,
                observations=observations,
            )
            return VerifyServerResult(
                accepted=accepted,
                outcome=outcome if persisted else "ignored",
                attempt=execution.attempts,
            )

        try:
            context = await self._context.get(command)
            observation = await self._verifier.verify(
                VerificationServer(
                    hostname=context.hostname,
                    port=context.port,
                    username=context.username,
                    host_key_fingerprint=context.host_key_fingerprint,
                ),
                WorkerPrivateKey(context.private_key.get_secret_value()),
            )
        except WorkerExecutionContextUnavailable:
            return await finish("failed", error_code="execution_context_rejected")
        except VpsVerificationError:
            outcome = "retry_scheduled"
            return await finish(outcome, error_code="connectivity_failed")
        except Exception:
            outcome = "retry_scheduled"
            return await finish(outcome, error_code="verification_error")
        return await finish("succeeded", observations=observation.as_payload())
