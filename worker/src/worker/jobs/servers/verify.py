"""Execute a fenced server verification without importing Hub business state."""

import httpx
from pydantic import BaseModel, ConfigDict, SecretStr

from ownlayer_contracts.infrastructure import (
    ServerVerificationCommand,
    ServerVerificationContext,
    ServerVerificationContextRequest,
)
from worker.jobs.servers.contracts import (
    ServerVerificationExecution,
    VerificationServer,
    VpsVerificationError,
    VpsVerificationProvider,
    WorkerPrivateKey,
)


class VerifyServerResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    accepted: bool
    outcome: str
    attempt: int


class ServerVerificationContextReader:
    def __init__(self, base_url: str, token: SecretStr) -> None:
        self._url = f"{base_url.rstrip('/')}/internal/server-verifications/context"
        self._token = token

    async def get(self, request: ServerVerificationContextRequest) -> ServerVerificationContext:
        timeout = httpx.Timeout(5.0, connect=2.0)
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            response = await client.post(
                self._url,
                json=request.model_dump(mode="json"),
                headers={"Authorization": f"Bearer {self._token.get_secret_value()}"},
            )
            response.raise_for_status()
            return ServerVerificationContext.model_validate_json(response.content)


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
            context = await self._context.get(
                ServerVerificationContextRequest(
                    operation_id=command.operation_id,
                    generation=command.generation,
                    expected_server_version=command.expected_server_version,
                )
            )
            observation = await self._verifier.verify(
                VerificationServer(
                    hostname=context.hostname,
                    port=context.port,
                    username=context.username,
                    host_key_fingerprint=context.host_key_fingerprint,
                ),
                WorkerPrivateKey(context.private_key.get_secret_value()),
            )
        except httpx.HTTPStatusError as error:
            code = (
                "execution_context_rejected"
                if error.response.status_code < 500
                else "context_unavailable"
            )
            retryable = error.response.status_code >= 500
            outcome = "retry_scheduled" if retryable else "failed"
            return await finish(outcome, error_code=code)
        except httpx.HTTPError, TimeoutError:
            outcome = "retry_scheduled"
            return await finish(outcome, error_code="context_unavailable")
        except VpsVerificationError:
            outcome = "retry_scheduled"
            return await finish(outcome, error_code="connectivity_failed")
        except Exception:
            outcome = "retry_scheduled"
            return await finish(outcome, error_code="verification_error")
        return await finish("succeeded", observations=observation.as_payload())
