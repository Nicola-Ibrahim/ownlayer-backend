"""Recover due or expired Worker-owned verification executions."""

from pydantic import BaseModel, ConfigDict

from hub.messages.infrastructure import ServerVerificationCommand
from worker.jobs.servers.contracts import ServerVerificationExecution
from worker.jobs.servers.verify import VerifyServerJob


class RecoverServerVerificationsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    recovered: int


class RecoverServerVerificationsJob:
    def __init__(
        self,
        execution: ServerVerificationExecution,
        verification: VerifyServerJob,
    ) -> None:
        self._execution = execution
        self._verification = verification

    async def execute(self) -> RecoverServerVerificationsResult:
        due = await self._execution.due_executions()
        recovered = 0
        for operation_id, generation, version, deadline_at in due:
            result = await self._verification.execute(
                ServerVerificationCommand(
                    operation_id=operation_id,
                    generation=generation,
                    expected_server_version=version,
                    deadline_at=deadline_at,
                )
            )
            recovered += int(result.outcome != "ignored")
        return RecoverServerVerificationsResult(recovered=recovered)
