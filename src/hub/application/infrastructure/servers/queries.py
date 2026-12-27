"""Read an organization-owned customer VPS status.."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.infrastructure.servers.configure_server import (
    ServerConfigurationResult,
    server_configuration_result,
)
from hub.application.infrastructure.servers.register_server import (
    CustomerVpsResult,
    customer_vps_result,
)
from hub.application.infrastructure.servers.verify_server import (
    ServerVerificationResult,
    server_verification_result,
)
from hub.application.interfaces.infrastructure import (
    CustomerVpsRepository,
    ServerConfigurationRepository,
    ServerVerificationRepository,
)
from hub.application.shared.errors import HubApplicationError
from shared.mediator import AuthorizationMetadata, Query, query_handler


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
        return server_verification_result(operation)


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
