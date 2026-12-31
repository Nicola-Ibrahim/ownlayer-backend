"""Recover due or expired Worker-owned verification executions."""

from pydantic import BaseModel, ConfigDict

from worker.jobs.servers.contracts import ServerVerificationExecution


class RecoverServerVerificationsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    recovered: int


class RecoverServerVerificationsJob:
    def __init__(
        self,
        execution: ServerVerificationExecution,
    ) -> None:
        self._execution = execution

    async def execute(self) -> RecoverServerVerificationsResult:
        recovered = await self._execution.recover_due()
        return RecoverServerVerificationsResult(recovered=recovered)
