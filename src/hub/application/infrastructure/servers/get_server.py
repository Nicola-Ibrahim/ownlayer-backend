"""Read an organization-owned customer VPS."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.infrastructure.servers.register_server import (
    CustomerVpsResult,
    customer_vps_result,
)
from hub.application.interfaces.infrastructure import CustomerVpsRepository
from hub.application.shared.errors import HubApplicationError


class GetServerQuery(BaseModel, Query[CustomerVpsResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="infrastructure.servers.read", resource="customer_vps"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    organization_id: UUID
    server_id: UUID


@query_handler(GetServerQuery)
class GetServerHandler:
    def __init__(self, servers: CustomerVpsRepository) -> None:
        self._servers = servers

    async def execute(self, query: GetServerQuery) -> CustomerVpsResult:
        server = await self._servers.get(
            organization_id=query.organization_id,
            server_id=query.server_id,
        )
        if server is None:
            raise HubApplicationError("not_found", "Server was not found", kind="not_found")
        return customer_vps_result(server)
