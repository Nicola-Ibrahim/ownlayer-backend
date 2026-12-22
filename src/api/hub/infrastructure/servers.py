"""Organization-scoped customer VPS onboarding endpoints."""

from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Request, Response
from fastapi.responses import StreamingResponse
from fastapi.sse import EventSourceResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from api.core.dependencies import Credentials
from api.core.errors import APIError, error_responses, raise_application_error
from api.core.sse import LastEventId, progress_urls, stream_progress_snapshots
from hub.application.infrastructure.servers.configure import (
    ConfigureServerCommand,
    ServerConfigurationResult,
)
from hub.application.infrastructure.servers.disconnect import DisconnectServerCommand
from hub.application.infrastructure.servers.queries import (
    GetServerConfigurationQuery,
    GetServerQuery,
    GetServerVerificationQuery,
    ListServersQuery,
)
from hub.application.infrastructure.servers.register import (
    CustomerVpsResult,
    RegisterServerCommand,
)
from hub.application.infrastructure.servers.verify import (
    ServerVerificationResult,
    VerifyServerCommand,
)
from hub.application.interfaces.infrastructure import MAX_SSH_PRIVATE_KEY_LENGTH
from hub.contracts import HubFacade

router = APIRouter(prefix="/organizations/{organization_id}/servers", tags=["infrastructure"])


class RegisterServerBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(min_length=1, max_length=100)
    hostname: str = Field(min_length=1, max_length=253)
    port: int = Field(default=22, ge=1, le=65535)
    username: str = Field(min_length=1, max_length=32)
    host_key_fingerprint: str = Field(pattern=r"^SHA256:[A-Za-z0-9+/]{43}$")
    private_key: SecretStr = Field(max_length=MAX_SSH_PRIVATE_KEY_LENGTH, repr=False)


class ServerVerificationAcceptedView(ServerVerificationResult):
    status_url: str
    events_url: str


class ServerConfigurationAcceptedView(ServerConfigurationResult):
    status_url: str
    events_url: str


@router.post(
    "",
    operation_id="register_server",
    response_model=CustomerVpsResult,
    status_code=201,
    responses=error_responses(400, 401, 403, 409, 422, 503),
)
@inject
async def register_server(
    organization_id: UUID,
    body: RegisterServerBody,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> CustomerVpsResult:
    command = RegisterServerCommand(organization_id=organization_id, **body.model_dump())
    result = await module.execute(command)
    return result.on_match(lambda value: value, raise_application_error)


@router.get(
    "",
    operation_id="list_servers",
    response_model=list[CustomerVpsResult],
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def list_servers(
    organization_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> list[CustomerVpsResult]:
    result = await module.query(ListServersQuery(organization_id=organization_id))
    return result.on_match(lambda value: list(value.items), raise_application_error)


@router.get(
    "/{server_id}",
    operation_id="get_server",
    response_model=CustomerVpsResult,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def get_server(
    organization_id: UUID,
    server_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> CustomerVpsResult:
    result = await module.query(
        GetServerQuery(organization_id=organization_id, server_id=server_id)
    )
    return result.on_match(lambda value: value, raise_application_error)


@router.post(
    "/{server_id}/verification",
    operation_id="verify_server",
    response_model=ServerVerificationAcceptedView,
    status_code=202,
    responses={
        **error_responses(401, 403, 404, 409, 422, 503),
        202: {"headers": {"Location": {"schema": {"type": "string"}}}},
    },
)
@inject
async def verify_server(
    organization_id: UUID,
    server_id: UUID,
    request: Request,
    response: Response,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> ServerVerificationAcceptedView:
    result = await module.execute(
        VerifyServerCommand(organization_id=organization_id, server_id=server_id)
    )
    operation = result.on_match(lambda value: value, raise_application_error)
    status_url, events_url = progress_urls(
        request,
        status_route_name="get_server_verification",
        events_route_name="stream_server_verification_events",
        path_parameters={"organization_id": organization_id, "server_id": server_id},
    )
    events_url = f"{events_url}?operation_id={operation.operation_id}"
    response.headers["Location"] = status_url
    return ServerVerificationAcceptedView(
        **operation.model_dump(), status_url=status_url, events_url=events_url
    )


@router.get(
    "/{server_id}/verification",
    operation_id="get_server_verification",
    response_model=ServerVerificationResult,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def get_server_verification(
    organization_id: UUID,
    server_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> ServerVerificationResult:
    result = await module.query(
        GetServerVerificationQuery(organization_id=organization_id, server_id=server_id)
    )
    return result.on_match(lambda value: value, raise_application_error)


@router.get(
    "/{server_id}/verification/events",
    operation_id="stream_server_verification_events",
    response_class=StreamingResponse,
    response_model=None,
    responses={
        200: {
            "description": "Current customer server verification status snapshots",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        },
        **error_responses(401, 403, 404, 422, 503),
    },
)
@inject
async def stream_server_verification_events(
    organization_id: UUID,
    server_id: UUID,
    operation_id: UUID,
    request: Request,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    last_event_id: LastEventId = None,
) -> EventSourceResponse:
    query = GetServerVerificationQuery(organization_id=organization_id, server_id=server_id)

    async def fetch_snapshot() -> ServerVerificationResult:
        result = await module.query(query)
        value = result.on_match(lambda item: item, raise_application_error)
        if value.operation_id != operation_id:
            raise APIError(404, "verification_not_found", "Server verification was not found")
        return value

    return await stream_progress_snapshots(
        request=request,
        fetch_snapshot=fetch_snapshot,
        terminal_statuses=frozenset({"succeeded", "failed", "cancelled"}),
        last_event_id=last_event_id,
        resource_name="server_verification",
    )


@router.post(
    "/{server_id}/configuration",
    operation_id="configure_server",
    response_model=ServerConfigurationAcceptedView,
    status_code=202,
    responses={
        **error_responses(401, 403, 404, 409, 422, 503),
        202: {"headers": {"Location": {"schema": {"type": "string"}}}},
    },
)
@inject
async def configure_server(
    organization_id: UUID,
    server_id: UUID,
    request: Request,
    response: Response,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> ServerConfigurationAcceptedView:
    result = await module.execute(
        ConfigureServerCommand(organization_id=organization_id, server_id=server_id)
    )
    operation = result.on_match(lambda value: value, raise_application_error)
    status_url, events_url = progress_urls(
        request,
        status_route_name="get_server_configuration",
        events_route_name="stream_server_configuration_events",
        path_parameters={"organization_id": organization_id, "server_id": server_id},
    )
    events_url = f"{events_url}?operation_id={operation.operation_id}"
    response.headers["Location"] = status_url
    return ServerConfigurationAcceptedView(
        **operation.model_dump(), status_url=status_url, events_url=events_url
    )


@router.get(
    "/{server_id}/configuration",
    operation_id="get_server_configuration",
    response_model=ServerConfigurationResult,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def get_server_configuration(
    organization_id: UUID,
    server_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> ServerConfigurationResult:
    result = await module.query(
        GetServerConfigurationQuery(organization_id=organization_id, server_id=server_id)
    )
    return result.on_match(lambda value: value, raise_application_error)


@router.get(
    "/{server_id}/configuration/events",
    operation_id="stream_server_configuration_events",
    response_class=StreamingResponse,
    response_model=None,
    responses={
        200: {
            "description": "Current customer server configuration status snapshots",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        },
        **error_responses(401, 403, 404, 422, 503),
    },
)
@inject
async def stream_server_configuration_events(
    organization_id: UUID,
    server_id: UUID,
    operation_id: UUID,
    request: Request,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    last_event_id: LastEventId = None,
) -> EventSourceResponse:
    query = GetServerConfigurationQuery(organization_id=organization_id, server_id=server_id)

    async def fetch_snapshot() -> ServerConfigurationResult:
        result = await module.query(query)
        value = result.on_match(lambda item: item, raise_application_error)
        if value.operation_id != operation_id:
            raise APIError(404, "configuration_not_found", "Server configuration was not found")
        return value

    return await stream_progress_snapshots(
        request=request,
        fetch_snapshot=fetch_snapshot,
        terminal_statuses=frozenset({"succeeded", "failed", "cancelled"}),
        last_event_id=last_event_id,
        resource_name="server_configuration",
    )


@router.delete(
    "/{server_id}",
    operation_id="disconnect_server",
    response_model=CustomerVpsResult,
    responses=error_responses(401, 403, 404, 409, 422, 503),
)
@inject
async def disconnect_server(
    organization_id: UUID,
    server_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> CustomerVpsResult:
    result = await module.execute(
        DisconnectServerCommand(organization_id=organization_id, server_id=server_id)
    )
    return result.on_match(lambda value: value, raise_application_error)
