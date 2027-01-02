"""Infrastructure resource request, inventory and lifecycle routes."""

from typing import Annotated, Literal, cast
from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Header, Request, Response
from fastapi.responses import StreamingResponse
from fastapi.sse import EventSourceResponse
from pydantic import TypeAdapter

from api.core.dependencies import Credentials
from api.core.errors import error_responses, raise_application_error
from api.core.pagination import (
    DEFAULT_PAGE_SIZE,
    PageCursor,
    PageLimit,
    decode_cursor,
    encode_cursor,
)
from api.core.sse import LastEventId, stream_progress_snapshots
from api.hub.resources.schemas import (
    AcceptedResourceOperation,
    ConnectionView,
    CurrentResourceOperationView,
    RenewRequest,
    ResourceOperationView,
    ResourcePage,
    ResourceRequest,
    ResourceStatus,
    ResourceView,
    VirtualMachineEndpointView,
)
from hub.application.resources.delete_resource import (
    DeleteResourceCommand,
)
from hub.application.resources.get_database_connection import (
    GetDatabaseConnectionQuery,
)
from hub.application.resources.get_resource import GetResourceQuery, GetResourceResult
from hub.application.resources.get_resource_operation import (
    GetResourceOperationQuery,
    OperationProgressReader,
)
from hub.application.resources.get_virtual_machine_endpoint import (
    GetVirtualMachineEndpointQuery,
)
from hub.application.resources.list_resources import (
    ListResourcesQuery,
)
from hub.application.resources.renew_resource_lease import (
    RenewResourceLeaseCommand,
)
from hub.application.resources.request_resource_provisioning import (  # noqa: E501
    RequestResourceProvisioningCommand,
    ResourceRequestInput,
)
from hub.infra.facade import HubFacade

router = APIRouter(prefix="/projects/{project_id}")

_TERMINAL_OPERATION_STATUSES = frozenset({"succeeded", "failed", "cancelled"})
_RESOURCE_REQUEST_INPUT = TypeAdapter(ResourceRequestInput)


@router.post(
    "/resources",
    operation_id="request_resource",
    summary="Request Resource",
    response_model=AcceptedResourceOperation,
    status_code=202,
    responses={
        **error_responses(400, 401, 403, 404, 409, 422, 503),
        202: {"headers": {"Location": {"schema": {"type": "string"}}}},
    },
    tags=["resources"],
)
@inject
async def request_resource(
    project_id: UUID,
    body: ResourceRequest,
    request: Request,
    response: Response,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    idempotency_key: Annotated[
        str,
        Header(
            alias="Idempotency-Key",
            min_length=1,
            max_length=128,
            pattern=r"^[A-Za-z0-9._:-]+$",
            description="Stable client-generated key reused when retrying the same request.",
        ),
    ],
) -> AcceptedResourceOperation:
    command = RequestResourceProvisioningCommand(
        project_id=project_id,
        request=_RESOURCE_REQUEST_INPUT.validate_python(body.model_dump(mode="python")),
        idempotency_key=idempotency_key,
    )
    result = await module.execute(command)

    operation = result.on_match(lambda value: value, raise_application_error)
    status_url = str(
        request.app.url_path_for(
            "get_resource_operation", project_id=project_id, operation_id=operation.operation_id
        )
    )
    events_url = str(
        request.app.url_path_for(
            "stream_resource_operation_events",
            project_id=project_id,
            operation_id=operation.operation_id,
        )
    )
    response.headers["Location"] = status_url
    return AcceptedResourceOperation(
        resource_id=operation.resource_id,
        operation_id=operation.operation_id,
        status=operation.status,
        status_url=status_url,
        events_url=events_url,
        replayed=operation.replayed,
    )


@router.get(
    "/resources",
    operation_id="list_resources",
    response_model=ResourcePage,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
    tags=["resources"],
)
@inject
async def list_resources(
    project_id: UUID,
    request: Request,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    cursor: PageCursor = None,
    limit: PageLimit = DEFAULT_PAGE_SIZE,
    status: ResourceStatus | None = None,
) -> ResourcePage:
    after = decode_cursor(cursor, UUID)
    query = ListResourcesQuery(
        project_id=project_id,
        after=after[0] if after else None,
        limit=limit,
        status=status.value if status is not None else None,
    )
    result = await module.query(query)
    return result.on_match(
        lambda result: ResourcePage(
            items=[_resource_view(request, row) for row in result.items[:limit]],
            next_cursor=(
                encode_cursor(str(result.items[limit - 1].id))
                if len(result.items) > limit
                else None
            ),
        ),
        raise_application_error,
    )


@router.get(
    "/resources/{resource_id}",
    operation_id="get_resource",
    response_model=ResourceView,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
    tags=["resources"],
)
@inject
async def get_resource(
    project_id: UUID,
    resource_id: UUID,
    request: Request,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> ResourceView:
    query = GetResourceQuery(project_id=project_id, resource_id=resource_id)
    result = await module.query(query)
    return result.on_match(lambda value: _resource_view(request, value), raise_application_error)


@router.get(
    "/resources/{resource_id}/endpoint",
    operation_id="get_virtual_machine_endpoint",
    response_model=VirtualMachineEndpointView,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
    tags=["resources"],
)
@inject
async def get_virtual_machine_endpoint(
    project_id: UUID,
    resource_id: UUID,
    response: Response,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> VirtualMachineEndpointView:
    response.headers["Cache-Control"] = "no-store"
    query = GetVirtualMachineEndpointQuery(project_id=project_id, resource_id=resource_id)
    result = await module.query(query)
    return result.on_match(
        lambda value: VirtualMachineEndpointView.model_validate(value),
        raise_application_error,
    )


@router.post(
    "/resources/{resource_id}/renew",
    operation_id="renew_resource_lease",
    response_model=ResourceView,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
    tags=["resources"],
)
@inject
async def renew_resource_lease(
    project_id: UUID,
    resource_id: UUID,
    body: RenewRequest,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> ResourceView:
    command = RenewResourceLeaseCommand(
        project_id=project_id,
        resource_id=resource_id,
        expected_revision=body.expected_revision,
        expires_at=body.expires_at,
    )
    result = await module.execute(command)
    return result.on_match(
        lambda value: ResourceView.model_validate(value),
        raise_application_error,
    )


@router.delete(
    "/resources/{resource_id}",
    operation_id="delete_resource",
    response_model=AcceptedResourceOperation,
    status_code=202,
    responses={
        **error_responses(400, 401, 403, 404, 409, 422, 503),
        202: {"headers": {"Location": {"schema": {"type": "string"}}}},
    },
    tags=["resources"],
)
@inject
async def delete_resource(
    project_id: UUID,
    resource_id: UUID,
    request: Request,
    response: Response,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> AcceptedResourceOperation:
    command = DeleteResourceCommand(project_id=project_id, resource_id=resource_id)
    result = await module.execute(command)
    accepted = result.on_match(
        lambda value: AcceptedResourceOperation(
            resource_id=value.resource_id,
            operation_id=value.operation_id,
            status=value.status,
            replayed=value.replayed,
            status_url=str(
                request.app.url_path_for(
                    "get_resource_operation",
                    project_id=project_id,
                    operation_id=value.operation_id,
                )
            ),
            events_url=str(
                request.app.url_path_for(
                    "stream_resource_operation_events",
                    project_id=project_id,
                    operation_id=value.operation_id,
                )
            ),
        ),
        raise_application_error,
    )
    response.headers["Location"] = accepted.status_url
    return accepted


def _resource_view(request: Request, value: GetResourceResult) -> ResourceView:
    data = value.model_dump()
    operation = value.current_operation
    if operation is not None:
        data["current_operation"] = CurrentResourceOperationView(
            id=operation.id,
            status=cast(
                Literal["pending", "running", "succeeded", "failed", "cancelled"],
                operation.status,
            ),
            status_url=str(
                request.app.url_path_for(
                    "get_resource_operation",
                    project_id=value.project_id,
                    operation_id=operation.id,
                )
            ),
            events_url=str(
                request.app.url_path_for(
                    "stream_resource_operation_events",
                    project_id=value.project_id,
                    operation_id=operation.id,
                )
            ),
        )
    return ResourceView.model_validate(data)


@router.post(
    "/resources/{resource_id}/connection",
    operation_id="get_database_connection",
    response_model=ConnectionView,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
    tags=["resources"],
)
@inject
async def get_database_connection(
    project_id: UUID,
    resource_id: UUID,
    response: Response,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> ConnectionView:
    response.headers["Cache-Control"] = "no-store"
    query = GetDatabaseConnectionQuery(project_id=project_id, resource_id=resource_id)
    result = await module.query(query)
    return result.on_match(
        lambda value: ConnectionView.model_validate(value),
        raise_application_error,
    )


@router.get(
    "/resource-operations/{operation_id}",
    operation_id="get_resource_operation",
    response_model=ResourceOperationView,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
    tags=["resources"],
)
@inject
async def get_resource_operation(
    project_id: UUID,
    operation_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> ResourceOperationView:
    result = await module.query(
        GetResourceOperationQuery(project_id=project_id, operation_id=operation_id)
    )
    return result.on_match(
        lambda value: ResourceOperationView.model_validate(value),
        raise_application_error,
    )


@router.get(
    "/resource-operations/{operation_id}/events",
    operation_id="stream_resource_operation_events",
    response_class=StreamingResponse,
    response_model=None,
    responses={
        200: {
            "description": "Server-sent operation status events",
            "content": {
                "text/event-stream": {
                    "schema": {"type": "string"},
                    "examples": {
                        "operationSnapshot": {
                            "summary": "Committed operation snapshot",
                            "value": (
                                "id: 3d9d4e0a76ce41b49b18900bf11b1511"
                                "11111111111111111111111111111111\n"
                                "event: operation.snapshot\n"
                                'data: {"action":"provision","attempts":1,'
                                '"id":"6af51f60-1d41-47d1-84e2-672eebf25344",'
                                '"next_attempt_at":"2026-12-26T14:30:00Z",'
                                '"resource_id":"4e8dbe0a-978f-4455-adca-6e9783340edc",'
                                '"status":"running"}\n\n'
                            ),
                        }
                    },
                }
            },
        },
        **error_responses(400, 401, 403, 404, 409, 422, 503),
    },
    tags=["resources"],
    summary="Stream committed resource operation status snapshots",
    description=(
        "Streams the latest committed operation snapshot and subsequent changes. "
        "Access is checked on every poll; reconnects may skip intermediate states."
    ),
)
@inject
async def stream_resource_operation_events(
    project_id: UUID,
    operation_id: UUID,
    request: Request,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    progress: FromDishka[OperationProgressReader],
    last_event_id: LastEventId = None,
) -> EventSourceResponse:
    query = GetResourceOperationQuery(project_id=project_id, operation_id=operation_id)
    updates = progress.updates(project_id, operation_id)

    async def fetch_snapshot() -> ResourceOperationView:
        result = await module.query(query)
        value = result.on_match(lambda item: item, raise_application_error)
        return ResourceOperationView.model_validate(value)

    async def wait_for_snapshot(_timeout: float) -> ResourceOperationView | None:
        try:
            result = await anext(updates)
        except StopAsyncIteration:
            return None
        value = result.on_match(lambda item: item, raise_application_error)
        return ResourceOperationView.model_validate(value)

    async def close_updates() -> None:
        await updates.aclose()

    return await stream_progress_snapshots(
        request=request,
        fetch_snapshot=fetch_snapshot,
        wait_for_snapshot=wait_for_snapshot,
        close_updates=close_updates,
        terminal_statuses=_TERMINAL_OPERATION_STATUSES,
        last_event_id=last_event_id,
        resource_name="operation",
        poll_interval_seconds=2.0,
        heartbeat_interval_seconds=15.0,
        timeout_seconds=15 * 60,
    )
