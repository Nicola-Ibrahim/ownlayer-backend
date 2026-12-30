"""Private service-only API for retrieving authorized verification context."""

import hmac

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Header, HTTPException, Response
from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from hub.application.shared.errors import HubApplicationError
from hub.server_verification_contracts import (
    ServerVerificationExecution,
)
from ownlayer_contracts.infrastructure import (
    ServerVerificationContext,
    ServerVerificationContextRequest,
)
from shared.authorization.contracts import AuthorizationDenied

router = APIRouter()
_NO_STORE_HEADERS = {"Cache-Control": "no-store", "Pragma": "no-cache"}


class WorkerContextSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BACKEND_", env_ignore_empty=True, hide_input_in_errors=True, frozen=True
    )
    server_verification_execution_enabled: bool = False
    worker_execution_token: SecretStr | None = Field(default=None, min_length=32, repr=False)

    @model_validator(mode="after")
    def enabled_boundary_has_service_token(self) -> WorkerContextSettings:
        if self.server_verification_execution_enabled and self.worker_execution_token is None:
            raise ValueError("Enabled server verification requires its Worker service token")
        return self


@router.post("/internal/server-verifications/context", response_model=ServerVerificationContext)
@inject
async def server_verification_context(
    command: ServerVerificationContextRequest,
    execution: FromDishka[ServerVerificationExecution],
    response: Response,
    authorization: str | None = Header(default=None),
) -> ServerVerificationContext:
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    settings = WorkerContextSettings()
    if not settings.server_verification_execution_enabled:
        raise HTTPException(
            status_code=503, detail="Server verification is disabled", headers=_NO_STORE_HEADERS
        )
    if settings.worker_execution_token is None:
        raise HTTPException(
            status_code=503,
            detail="Service authentication is unavailable",
            headers=_NO_STORE_HEADERS,
        )
    expected = f"Bearer {settings.worker_execution_token.get_secret_value()}"
    if authorization is None or not hmac.compare_digest(authorization, expected):
        raise HTTPException(
            status_code=401, detail="Service authentication failed", headers=_NO_STORE_HEADERS
        )
    result = await execution.get_server_verification_context(
        operation_id=command.operation_id,
        generation=command.generation,
        expected_server_version=command.expected_server_version,
    )
    if result.is_fail:
        error = result.failure.error
        if isinstance(error, AuthorizationDenied):
            raise HTTPException(
                status_code=403,
                detail="Execution context is unavailable",
                headers=_NO_STORE_HEADERS,
            )
        if isinstance(error, HubApplicationError):
            status = {
                "not_found": 404,
                "conflict": 409,
                "invalid": 422,
                "forbidden": 403,
                "unavailable": 503,
                "upstream_failure": 503,
                "internal": 503,
                "response_too_large": 502,
            }[error.kind]
            raise HTTPException(status_code=status, detail=error.message, headers=_NO_STORE_HEADERS)
        raise HTTPException(
            status_code=503,
            detail="Execution context is temporarily unavailable",
            headers=_NO_STORE_HEADERS,
        )
    return result.value
