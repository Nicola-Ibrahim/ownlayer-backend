"""Private service-only API for retrieving authorized verification context."""

import hmac
from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from hub.server_verification_contracts import (
    ServerVerificationContext,
    ServerVerificationExecution,
)

router = APIRouter()


class WorkerContextSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BACKEND_", env_ignore_empty=True, hide_input_in_errors=True, frozen=True
    )
    worker_execution_token: SecretStr = Field(min_length=32, repr=False)


class ServerVerificationContextRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    operation_id: UUID
    generation: int = Field(ge=0)
    expected_server_version: int = Field(ge=0)


@router.post("/internal/server-verifications/context", response_model=ServerVerificationContext)
@inject
async def server_verification_context(
    command: ServerVerificationContextRequest,
    execution: FromDishka[ServerVerificationExecution],
    authorization: str | None = Header(default=None),
) -> ServerVerificationContext:
    expected = f"Bearer {WorkerContextSettings().worker_execution_token.get_secret_value()}"  # type: ignore[call-arg]
    if authorization is None or not hmac.compare_digest(authorization, expected):
        raise HTTPException(status_code=401, detail="Service authentication failed")
    result = await execution.get_server_verification_context(
        operation_id=command.operation_id,
        generation=command.generation,
        expected_server_version=command.expected_server_version,
    )
    if result.is_fail:
        raise HTTPException(status_code=403, detail="Execution context is unavailable")
    return result.value
