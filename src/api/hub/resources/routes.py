"""Infrastructure resource request, inventory and lifecycle routes."""

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Header, Request, Response
from fastapi.responses import StreamingResponse

from api.core.dependencies import ProjectCredentials
from api.core.errors import error_responses, raise_application_error
from api.core.pagination import (
    DEFAULT_PAGE_SIZE,
    PageLimit,
    decode_cursor,
    encode_cursor,
)
from api.hub.resources.schemas import (
    AcceptedResourceOperation,
    ConnectionView,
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
from hub.application.resources.get_resource import (
    GetResourceQuery,
)
from hub.application.resources.get_resource_operation import GetResourceOperationQuery
from hub.application.resources.get_virtual_machine_endpoint import (
    GetVirtualMachineEndpointQuery,
)
from hub.application.resources.list_resources import (
    ListResourcesQuery,
)
from hub.application.resources.read_connection import (
    GetDatabaseConnectionQuery,
)
from hub.application.resources.renew_resource_lease import (
    RenewResourceLeaseCommand,
)
from hub.application.resources.request_resource import (  # noqa: E501
    RequestResourceCommand,
    ResourceRequestInput,
)
from hub.contracts import HubFacade

router = APIRouter()

_MAX_STREAM_SECONDS = 15 * 60
_TERMINAL_OPERATION_STATUSES = {"succeeded", "failed", "cancelled"}


@router.post(
    "/projects/{project_id}/resources",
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
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
    idempotency_key: Annotated[
        str, Header(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")
    ],
) -> AcceptedResourceOperation:
    command = RequestResourceCommand(
        project_id=project_id,
        request=ResourceRequestInput(**body.model_dump()),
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
    )


@router.get(
    "/projects/{project_id}/resources",
    operation_id="list_resources",
    response_model=ResourcePage,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
    tags=["resources"],
)
@inject
async def list_resources(
    project_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
    cursor: str | None = None,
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
            items=[ResourceView.model_validate(row.model_dump()) for row in result.items[:limit]],
            next_cursor=(
                encode_cursor(str(result.items[limit - 1].id))
                if len(result.items) > limit
                else None
            ),
        ),
        raise_application_error,
    )


@router.get(
    "/projects/{project_id}/resources/{resource_id}",
    operation_id="get_resource",
    response_model=ResourceView,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
    tags=["resources"],
)
@inject
async def get_resource(
    project_id: UUID,
    resource_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> ResourceView:
    query = GetResourceQuery(project_id=project_id, resource_id=resource_id)
    result = await module.query(query)
    return result.on_match(
        lambda value: ResourceView.model_validate(value.model_dump()), raise_application_error
    )


@router.get(
    "/projects/{project_id}/resources/{resource_id}/endpoint",
    operation_id="get_virtual_machine_endpoint",
    response_model=VirtualMachineEndpointView,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
    tags=["resources"],
)
@inject
async def get_virtual_machine_endpoint(
    project_id: UUID,
    resource_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> VirtualMachineEndpointView:
    query = GetVirtualMachineEndpointQuery(project_id=project_id, resource_id=resource_id)
    result = await module.query(query)
    return result.on_match(
        lambda value: VirtualMachineEndpointView.model_validate(value.model_dump()),
        raise_application_error,
    )


@router.post(
    "/projects/{project_id}/resources/{resource_id}/renew",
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
    _credentials: ProjectCredentials,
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
        lambda value: ResourceView.model_validate(value.model_dump()), raise_application_error
    )


@router.delete(
    "/projects/{project_id}/resources/{resource_id}",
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
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> AcceptedResourceOperation:
    command = DeleteResourceCommand(project_id=project_id, resource_id=resource_id)
    result = await module.execute(command)
    accepted = result.on_match(
        lambda value: AcceptedResourceOperation(
            resource_id=value.resource_id,
            operation_id=value.operation_id,
            status=value.status,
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


@router.post(
    "/projects/{project_id}/resources/{resource_id}/connection",
    operation_id="get_database_connection",
    response_model=ConnectionView,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
    tags=["resources"],
)
@inject
async def get_database_connection(
    project_id: UUID,
    resource_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> ConnectionView:
    query = GetDatabaseConnectionQuery(project_id=project_id, resource_id=resource_id)
    result = await module.query(query)
    return result.on_match(
        lambda value: ConnectionView.model_validate(value.model_dump()), raise_application_error
    )


@router.get(
    "/projects/{project_id}/resource-operations/{operation_id}",
    operation_id="get_resource_operation",
    response_model=ResourceOperationView,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
    tags=["resources"],
)
@inject
async def get_resource_operation(
    project_id: UUID,
    operation_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> ResourceOperationView:
    result = await module.query(
        GetResourceOperationQuery(project_id=project_id, operation_id=operation_id)
    )
    return result.on_match(
        lambda value: ResourceOperationView.model_validate(value.model_dump()),
        raise_application_error,
    )


@router.get(
    "/projects/{project_id}/resource-operations/{operation_id}/events",
    operation_id="stream_resource_operation_events",
    response_class=StreamingResponse,
    response_model=None,
    responses={
        200: {
            "description": "Server-sent operation status events",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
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
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    query = GetResourceOperationQuery(project_id=project_id, operation_id=operation_id)
    initial = await module.query(query)
    initial.on_match(lambda value: value, raise_application_error)

    async def stream() -> AsyncIterator[str]:
        previous_revision = last_event_id
        deadline = asyncio.get_running_loop().time() + _MAX_STREAM_SECONDS
        async for result in module.stream_operation_progress(project_id, operation_id):
            if asyncio.get_running_loop().time() >= deadline or await request.is_disconnected():
                return
            details = result.on_match(lambda value: value, raise_application_error)
            snapshot = ResourceOperationView.model_validate(details)
            payload = snapshot.model_dump(mode="json")
            revision = _operation_snapshot_revision(payload)
            if revision != previous_revision:
                event = (
                    "operation.terminal"
                    if snapshot.status in _TERMINAL_OPERATION_STATUSES
                    else "operation.snapshot"
                )
                yield _operation_sse_event(event, revision, payload)
                previous_revision = revision
            if snapshot.status in _TERMINAL_OPERATION_STATUSES:
                return
            yield ": keep-alive\n\n"

        yield _operation_sse_event(
            "stream.timeout",
            _operation_snapshot_revision(
                {"id": str(operation_id), "at": datetime.now(UTC).isoformat()}
            ),
            {"id": str(operation_id)},
        )

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


def _operation_snapshot_revision(payload: dict[str, object]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _operation_sse_event(event: str, event_id: str, payload: dict[str, object]) -> str:
    data = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return f"id: {event_id}\nevent: {event}\ndata: {data}\n\n"
