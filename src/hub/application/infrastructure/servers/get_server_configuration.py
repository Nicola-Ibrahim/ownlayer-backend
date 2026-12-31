"""Read the latest or a selected server configuration operation."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.infrastructure.servers.request_server_configuration import (
    ServerConfigurationResult,
    server_configuration_result,
)
from hub.application.interfaces.infrastructure import ServerConfigurationRepository
from hub.application.shared.errors import HubApplicationError


class GetServerConfigurationQuery(BaseModel, Query[ServerConfigurationResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="infrastructure.servers.read", resource="customer_vps"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    organization_id: UUID
    server_id: UUID
    operation_id: UUID | None = None


@query_handler(GetServerConfigurationQuery)
class GetServerConfigurationHandler:
    def __init__(self, configurations: ServerConfigurationRepository) -> None:
        self._configurations = configurations

    async def execute(self, query: GetServerConfigurationQuery) -> ServerConfigurationResult:
        operation = (
            await self._configurations.get_by_id(
                organization_id=query.organization_id,
                server_id=query.server_id,
                operation_id=query.operation_id,
            )
            if query.operation_id is not None
            else await self._configurations.get_latest(
                organization_id=query.organization_id,
                server_id=query.server_id,
            )
        )
        if operation is None:
            raise HubApplicationError(
                "configuration_not_found",
                "Server configuration was not found",
                kind="not_found",
            )
        return server_configuration_result(operation)
