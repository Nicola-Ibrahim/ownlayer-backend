"""Read the private endpoint of an owned, ready virtual machine."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.interfaces.resources import ResourceRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import ResourceNotReady
from hub.domain.resources.specification import VirtualMachineSpecification


class VirtualMachineEndpointResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    host: str
    port: int
    expires_at: datetime
    instructions: str


class GetVirtualMachineEndpointQuery(BaseModel, Query[VirtualMachineEndpointResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="resources.virtual_machines.endpoint.get", resource="resource"
    )

    project_id: UUID
    resource_id: UUID


@query_handler(GetVirtualMachineEndpointQuery)
class GetVirtualMachineEndpointHandler:
    def __init__(self, repository: ResourceRepository) -> None:
        self._repository = repository

    async def execute(self, query: GetVirtualMachineEndpointQuery) -> VirtualMachineEndpointResult:
        resource = await self._repository.get_for_update(
            resource_id=query.resource_id, project_id=query.project_id, shared_lock=True
        )
        if not isinstance(resource.specification, VirtualMachineSpecification):
            raise HubApplicationError(
                "resource_type_unsupported",
                "Private endpoints are available only for virtual-machine resources",
                kind="conflict",
            )

        now = await self._repository.current_time()
        try:
            resource.require_connection(now)
        except ResourceNotReady as error:
            raise HubApplicationError(
                "resource_not_ready", "Virtual-machine endpoint is not available", kind="conflict"
            ) from error

        endpoint = resource.endpoint
        assert endpoint is not None
        return VirtualMachineEndpointResult(
            host=endpoint.host,
            port=endpoint.port,
            expires_at=resource.lease.expires_at,
            instructions=(
                "This is a private endpoint. Access requires an approved private network route "
                "and credentials configured for the selected infrastructure target."
            ),
        )
