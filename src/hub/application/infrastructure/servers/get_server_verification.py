"""Read the latest or a selected server verification operation."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.infrastructure.servers.request_server_verification import (
    ServerVerificationResult,
)
from hub.application.interfaces.infrastructure import ServerVerificationRepository
from hub.application.shared.errors import HubApplicationError


class GetServerVerificationQuery(BaseModel, Query[ServerVerificationResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="infrastructure.servers.read", resource="customer_vps"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    organization_id: UUID
    server_id: UUID
    operation_id: UUID | None = None


@query_handler(GetServerVerificationQuery)
class GetServerVerificationHandler:
    def __init__(self, verifications: ServerVerificationRepository) -> None:
        self._verifications = verifications

    async def execute(self, query: GetServerVerificationQuery) -> ServerVerificationResult:
        operation = (
            await self._verifications.get_by_id(
                organization_id=query.organization_id,
                server_id=query.server_id,
                operation_id=query.operation_id,
            )
            if query.operation_id is not None
            else await self._verifications.get_latest(
                organization_id=query.organization_id,
                server_id=query.server_id,
            )
        )
        if operation is None:
            raise HubApplicationError(
                "verification_not_found",
                "Server verification was not found",
                kind="not_found",
            )
        return ServerVerificationResult(
            operation_id=operation.id,
            organization_id=operation.organization_id,
            server_id=operation.server_id,
            status=operation.status,
            attempts=operation.attempts,
            created_at=operation.created_at,
            completed_at=operation.completed_at,
            error_code=operation.error_code,
        )
