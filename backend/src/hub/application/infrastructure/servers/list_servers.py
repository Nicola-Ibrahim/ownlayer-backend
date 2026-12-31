"""List customer VPS records owned by an organization."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.infrastructure.servers.register_server import (
    CustomerVpsResult,
    customer_vps_result,
)
from hub.application.interfaces.infrastructure import CustomerVpsRepository


class ListServersResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[CustomerVpsResult, ...]
    has_more: bool


class ListServersQuery(BaseModel, Query[ListServersResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="infrastructure.servers.list", resource="customer_vps"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    organization_id: UUID
    after: UUID | None = None
    limit: int = Field(default=50, ge=1, le=100)


@query_handler(ListServersQuery)
class ListServersHandler:
    def __init__(self, servers: CustomerVpsRepository) -> None:
        self._servers = servers

    async def execute(self, query: ListServersQuery) -> ListServersResult:
        servers = await self._servers.list(
            organization_id=query.organization_id,
            after=query.after,
            limit=query.limit + 1,
        )
        return ListServersResult(
            items=tuple(customer_vps_result(server) for server in servers[: query.limit]),
            has_more=len(servers) > query.limit,
        )
