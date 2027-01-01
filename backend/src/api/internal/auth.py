"""Worker-only authentication for the private execution API."""

import hmac
from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Header, HTTPException, Response
from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

NO_STORE_HEADERS = {"Cache-Control": "no-store", "Pragma": "no-cache"}


class WorkerContextSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BACKEND_", env_ignore_empty=True, hide_input_in_errors=True, frozen=True
    )

    server_verification_execution_enabled: bool = False
    customer_server_execution_enabled: bool = False
    terraform_execution_enabled: bool = False
    deployment_provider_enabled: bool = False
    local_provider_enabled: bool = False
    rds_provider_enabled: bool = False
    ec2_vm_provider_enabled: bool = False
    source_control_execution_enabled: bool = False
    hosting_execution_enabled: bool = False
    delivery_execution_enabled: bool = False
    worker_execution_token: SecretStr | None = Field(default=None, min_length=32, repr=False)

    @model_validator(mode="after")
    def enabled_boundary_has_service_token(self) -> WorkerContextSettings:
        enabled = (
            self.server_verification_execution_enabled
            or self.customer_server_execution_enabled
            or self.terraform_execution_enabled
            or self.deployment_provider_enabled
            or self.local_provider_enabled
            or self.rds_provider_enabled
            or self.ec2_vm_provider_enabled
            or self.source_control_execution_enabled
            or self.hosting_execution_enabled
            or self.delivery_execution_enabled
        )
        if enabled and self.worker_execution_token is None:
            raise ValueError("Enabled Worker execution requires its service token")
        return self

    @property
    def resource_execution_enabled(self) -> bool:
        return any(
            (
                self.local_provider_enabled,
                self.rds_provider_enabled,
                self.ec2_vm_provider_enabled,
                self.deployment_provider_enabled,
            )
        )


def worker_authentication(feature: str, disabled_detail: str) -> Callable[..., Awaitable[None]]:
    """Return the shared feature gate and constant-time Worker token dependency."""

    async def authenticate_worker(
        response: Response,
        authorization: Annotated[str | None, Header()] = None,
    ) -> None:
        response.headers.update(NO_STORE_HEADERS)
        settings = WorkerContextSettings()
        if not bool(getattr(settings, feature, False)):
            raise HTTPException(status_code=503, detail=disabled_detail, headers=NO_STORE_HEADERS)
        if settings.worker_execution_token is None:
            raise HTTPException(
                status_code=503,
                detail="Service authentication is unavailable",
                headers=NO_STORE_HEADERS,
            )
        expected = f"Bearer {settings.worker_execution_token.get_secret_value()}"
        if authorization is None or not hmac.compare_digest(authorization, expected):
            raise HTTPException(
                status_code=401,
                detail="Service authentication failed",
                headers=NO_STORE_HEADERS,
            )

    return authenticate_worker
