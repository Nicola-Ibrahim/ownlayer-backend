"""Execute a fenced Terraform stage using a short lived Backend context."""

import httpx
from pydantic import BaseModel, ConfigDict, SecretStr

from ownlayer_contracts.infrastructure import (
    TerraformExecutionCommand,
    TerraformExecutionContext,
    TerraformExecutionContextRequest,
)
from worker.jobs.terraform.contracts import (
    TerraformContextReader,
    TerraformExecution,
    TerraformExecutor,
    TerraformExecutorError,
    terraform_worker_inputs,
)


class ExecuteTerraformResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    accepted: bool
    outcome: str
    attempt: int


class TerraformExecutionContextReader(TerraformContextReader):
    def __init__(self, base_url: str, token: SecretStr) -> None:
        self._url = f"{base_url.rstrip('/')}/internal/terraform-executions/context"
        self._token = token

    async def get(self, command: TerraformExecutionCommand) -> TerraformExecutionContext:
        request = TerraformExecutionContextRequest.model_validate(command.model_dump(mode="python"))
        timeout = httpx.Timeout(5.0, connect=2.0)
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            response = await client.post(
                self._url,
                json=request.model_dump(mode="json"),
                headers={"Authorization": f"Bearer {self._token.get_secret_value()}"},
            )
            response.raise_for_status()
            return TerraformExecutionContext.model_validate_json(response.content)


class ExecuteTerraformJob:
    def __init__(
        self,
        execution: TerraformExecution,
        context_reader: TerraformContextReader,
        executor: TerraformExecutor,
    ) -> None:
        self._execution = execution
        self._context = context_reader
        self._executor = executor

    async def execute(self, command: TerraformExecutionCommand) -> ExecuteTerraformResult:
        try:
            context = await self._context.get(command)
            self._validate_context(command, context)
        except httpx.HTTPStatusError as error:
            if error.response.status_code >= 500:
                raise RuntimeError(
                    "Backend Terraform context is temporarily unavailable"
                ) from error
            return ExecuteTerraformResult(
                accepted=False,
                outcome="ignored",
                attempt=0,
            )
        except (httpx.HTTPError, TimeoutError) as error:
            raise RuntimeError("Backend Terraform context is temporarily unavailable") from error

        accepted = await self._execution.accept(command, context.connection_version)
        if accepted is None:
            return ExecuteTerraformResult(accepted=False, outcome="conflict", attempt=0)
        claim = await self._execution.claim(command)
        if claim is None:
            return ExecuteTerraformResult(accepted=accepted, outcome="ignored", attempt=0)

        connection, stack, run = terraform_worker_inputs(context)
        try:
            if command.stage == "plan":
                plan = await self._executor.plan(connection, stack, run)
                result: dict[str, object] = {
                    "plan_digest": plan.digest,
                    "plan_storage_key": plan.storage_key,
                    "plan_summary": plan.summary,
                }
            else:
                if context.plan_digest is None or not context.approved:
                    raise ValueError("Backend did not authorize the approved Terraform plan")
                outputs = await self._executor.apply(connection, stack, run)
                result = {"plan_digest": context.plan_digest, "outputs": outputs}
        except TerraformExecutorError as error:
            persisted = await self._execution.finish(
                claim,
                outcome="failed",
                error_code=error.error_code,
            )
            return ExecuteTerraformResult(
                accepted=accepted,
                outcome="failed" if persisted else "ignored",
                attempt=claim.attempt,
            )
        except Exception:
            persisted = await self._execution.finish(
                claim, outcome="failed", error_code="execution_failed"
            )
            return ExecuteTerraformResult(
                accepted=accepted,
                outcome="failed" if persisted else "ignored",
                attempt=claim.attempt,
            )

        persisted = await self._execution.finish(claim, outcome="succeeded", result=result)
        return ExecuteTerraformResult(
            accepted=accepted,
            outcome="succeeded" if persisted else "ignored",
            attempt=claim.attempt,
        )

    async def recover_due(self, *, limit: int = 100) -> int:
        return await self._execution.recover_due(limit=limit)

    @staticmethod
    def _validate_context(
        command: TerraformExecutionCommand, context: TerraformExecutionContext
    ) -> None:
        if (
            context.run_id != command.run_id
            or context.generation != command.generation
            or context.stage != command.stage
            or context.stack_revision != command.stack_revision
            or context.stack_version != command.expected_stack_version
        ):
            raise ValueError("Backend returned a stale Terraform context")
        if command.stage == "apply" and (
            not context.approved or context.plan_digest is None or context.plan_storage_key is None
        ):
            raise ValueError("Backend did not authorize the approved Terraform plan")
