"""Organization-scoped customer VPS onboarding endpoints."""

from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Request, Response
from fastapi.responses import StreamingResponse
from fastapi.sse import EventSourceResponse

from api.core.dependencies import Credentials
from api.core.errors import error_responses, raise_application_error
from api.core.pagination import PageCursor, PageLimit, decode_cursor, encode_cursor
from api.core.sse import LastEventId, progress_urls, stream_progress_snapshots
from api.hub.infrastructure.servers.schemas import (
    CustomerVpsPage,
    RegisterServerBody,
    ServerConfigurationAcceptedView,
    ServerVerificationAcceptedView,
)
from hub.application.infrastructure.servers.disconnect_server import DisconnectServerCommand
from hub.application.infrastructure.servers.get_server import GetServerQuery
from hub.application.infrastructure.servers.get_server_configuration import (
    GetServerConfigurationQuery,
)
from hub.application.infrastructure.servers.get_server_verification import (
    GetServerVerificationQuery,
)
from hub.application.infrastructure.servers.list_servers import ListServersQuery
from hub.application.infrastructure.servers.register_server import (
    CustomerVpsResult,
    RegisterServerCommand,
)
from hub.application.infrastructure.servers.request_server_configuration import (
    RequestServerConfigurationCommand,
    ServerConfigurationResult,
)
from hub.application.infrastructure.servers.request_server_verification import (
    RequestServerVerificationCommand,
    ServerVerificationResult,
)
from hub.contracts import HubFacade

router = APIRouter(prefix="/organizations/{organization_id}/servers", tags=["infrastructure"])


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
    response_model=CustomerVpsPage,
    responses=error_responses(400, 401, 403, 404, 422, 503),
)
@inject
async def list_servers(
    organization_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    limit: PageLimit = 50,
    cursor: PageCursor = None,
) -> CustomerVpsPage:
    after = decode_cursor(cursor, UUID)
    result = await module.query(
        ListServersQuery(
            organization_id=organization_id,
            after=after[0] if after else None,
            limit=limit,
        )
    )
    return result.on_match(
        lambda value: CustomerVpsPage(
            items=list(value.items),
            next_cursor=(
                encode_cursor(str(value.items[-1].server_id))
                if value.has_more and value.items
                else None
            ),
        ),
        raise_application_error,
    )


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
        RequestServerVerificationCommand(organization_id=organization_id, server_id=server_id)
    )
    operation = result.on_match(lambda value: value, raise_application_error)
    status_url, events_url = progress_urls(
        request,
        status_route_name="get_server_verification_execution",
        events_route_name="stream_server_verification_execution_events",
        path_parameters={
            "organization_id": organization_id,
            "server_id": server_id,
            "operation_id": operation.operation_id,
        },
    )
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
    "/{server_id}/verification/operations/{operation_id}",
    operation_id="get_server_verification_execution",
    response_model=ServerVerificationResult,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def get_server_verification_execution(
    organization_id: UUID,
    server_id: UUID,
    operation_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> ServerVerificationResult:
    result = await module.query(
        GetServerVerificationQuery(
            organization_id=organization_id, server_id=server_id, operation_id=operation_id
        )
    )
    return result.on_match(lambda value: value, raise_application_error)


@router.get(
    "/{server_id}/verification/operations/{operation_id}/events",
    operation_id="stream_server_verification_execution_events",
    response_class=StreamingResponse,
    response_model=None,
    responses={
        200: {
            "description": "Status snapshots for one customer server verification execution",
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
    query = GetServerVerificationQuery(
        organization_id=organization_id, server_id=server_id, operation_id=operation_id
    )

    async def fetch_snapshot() -> ServerVerificationResult:
        result = await module.query(query)
        value = result.on_match(lambda item: item, raise_application_error)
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
        RequestServerConfigurationCommand(organization_id=organization_id, server_id=server_id)
    )
    operation = result.on_match(lambda value: value, raise_application_error)
    status_url, events_url = progress_urls(
        request,
        status_route_name="get_server_configuration_execution",
        events_route_name="stream_server_configuration_execution_events",
        path_parameters={
            "organization_id": organization_id,
            "server_id": server_id,
            "operation_id": operation.operation_id,
        },
    )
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
    "/{server_id}/configuration/operations/{operation_id}",
    operation_id="get_server_configuration_execution",
    response_model=ServerConfigurationResult,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def get_server_configuration_execution(
    organization_id: UUID,
    server_id: UUID,
    operation_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> ServerConfigurationResult:
    result = await module.query(
        GetServerConfigurationQuery(
            organization_id=organization_id, server_id=server_id, operation_id=operation_id
        )
    )
    return result.on_match(lambda value: value, raise_application_error)


@router.get(
    "/{server_id}/configuration/operations/{operation_id}/events",
    operation_id="stream_server_configuration_execution_events",
    response_class=StreamingResponse,
    response_model=None,
    responses={
        200: {
            "description": "Status snapshots for one customer server configuration execution",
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
    query = GetServerConfigurationQuery(
        organization_id=organization_id, server_id=server_id, operation_id=operation_id
    )

    async def fetch_snapshot() -> ServerConfigurationResult:
        result = await module.query(query)
        value = result.on_match(lambda item: item, raise_application_error)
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
