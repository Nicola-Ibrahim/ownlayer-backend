"""Project-scoped environment-instance monitoring endpoints."""

from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Request, Response, status
from fastapi.responses import StreamingResponse
from fastapi.sse import EventSourceResponse

from api.core.dependencies import Credentials
from api.core.errors import error_responses, raise_application_error
from api.core.pagination import (
    DEFAULT_PAGE_SIZE,
    PageCursor,
    PageLimit,
    decode_cursor,
    encode_cursor,
)
from api.core.sse import LastEventId, progress_urls, stream_progress_snapshots
from api.hub.environments.schemas import (
    EnvironmentCleanupRequestedView,
    EnvironmentInstancePage,
    EnvironmentInstanceView,
    PreviewEnvironmentAcceptedView,
    PreviewEnvironmentRequest,
)
from hub.application.environments.delete_instance import DeleteEnvironmentInstanceCommand
from hub.application.environments.get_environment_instance import GetEnvironmentInstanceQuery
from hub.application.environments.list_environment_instances import ListEnvironmentInstancesQuery
from hub.application.environments.request_preview_environment import (
    RequestPreviewEnvironmentCommand,
)
from hub.contracts import HubFacade

router = APIRouter(prefix="/projects/{project_id}")


@router.delete(
    "/environment-instances/{instance_id}",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=EnvironmentCleanupRequestedView,
    responses={
        **error_responses(401, 403, 404, 409, 422, 503),
        202: {"headers": {"Location": {"schema": {"type": "string"}}}},
    },
    tags=["environments"],
)
@inject
async def delete_environment_instance(
    project_id: UUID,
    instance_id: UUID,
    request: Request,
    response: Response,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> EnvironmentCleanupRequestedView:
    result = await module.execute(
        DeleteEnvironmentInstanceCommand(project_id=project_id, instance_id=instance_id)
    )
    value = result.on_match(lambda item: item, raise_application_error)
    status_url, events_url = progress_urls(
        request,
        status_route_name="get_environment_instance",
        events_route_name="stream_environment_instance_events",
        path_parameters={"project_id": project_id, "instance_id": instance_id},
    )
    response.headers["Location"] = status_url
    return EnvironmentCleanupRequestedView(
        **value.model_dump(), status_url=status_url, events_url=events_url
    )


@router.post(
    "/preview-environments",
    operation_id="request_preview_environment",
    response_model=PreviewEnvironmentAcceptedView,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **error_responses(401, 403, 404, 409, 422, 503),
        202: {"headers": {"Location": {"schema": {"type": "string"}}}},
    },
    tags=["environments"],
)
@inject
async def request_preview_environment(
    project_id: UUID,
    request: PreviewEnvironmentRequest,
    http_request: Request,
    response: Response,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> PreviewEnvironmentAcceptedView:
    command = RequestPreviewEnvironmentCommand(
        project_id=project_id,
        **request.model_dump(),
    )
    result = await module.execute(command)
    accepted = result.on_match(
        lambda value: PreviewEnvironmentAcceptedView.model_validate(value.model_dump()),
        raise_application_error,
    )
    status_url, events_url = progress_urls(
        http_request,
        status_route_name="get_environment_instance",
        events_route_name="stream_environment_instance_events",
        path_parameters={"project_id": project_id, "instance_id": accepted.environment_id},
    )
    response.headers["Location"] = status_url
    return accepted.model_copy(update={"status_url": status_url, "events_url": events_url})


@router.get(
    "/environment-instances",
    operation_id="list_environment_instances",
    response_model=EnvironmentInstancePage,
    responses=error_responses(400, 401, 403, 404, 422, 503),
    tags=["environments"],
)
@inject
async def list_environment_instances(
    project_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    cursor: PageCursor = None,
    limit: PageLimit = DEFAULT_PAGE_SIZE,
    status: str | None = None,
) -> EnvironmentInstancePage:
    after = decode_cursor(cursor, UUID)
    query = ListEnvironmentInstancesQuery(
        project_id=project_id,
        after=after[0] if after else None,
        limit=limit,
        status=status,
    )
    result = await module.query(query)
    return result.on_match(
        lambda value: EnvironmentInstancePage(
            items=[
                EnvironmentInstanceView.model_validate(item.model_dump()) for item in value.items
            ],
            next_cursor=(
                encode_cursor(str(value.items[-1].id)) if value.has_more and value.items else None
            ),
        ),
        raise_application_error,
    )


@router.get(
    "/environment-instances/{instance_id}",
    operation_id="get_environment_instance",
    response_model=EnvironmentInstanceView,
    responses=error_responses(401, 403, 404, 422, 503),
    tags=["environments"],
)
@inject
async def get_environment_instance(
    project_id: UUID,
    instance_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> EnvironmentInstanceView:
    result = await module.query(
        GetEnvironmentInstanceQuery(project_id=project_id, instance_id=instance_id)
    )
    return result.on_match(
        lambda value: EnvironmentInstanceView.model_validate(value.model_dump()),
        raise_application_error,
    )


@router.get(
    "/environment-instances/{instance_id}/events",
    operation_id="stream_environment_instance_events",
    response_class=StreamingResponse,
    response_model=None,
    responses={
        200: {
            "description": "Current preview environment status snapshots",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        },
        **error_responses(401, 403, 404, 422, 503),
    },
    tags=["environments"],
)
@inject
async def stream_environment_instance_events(
    project_id: UUID,
    instance_id: UUID,
    request: Request,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    last_event_id: LastEventId = None,
) -> EventSourceResponse:
    query = GetEnvironmentInstanceQuery(project_id=project_id, instance_id=instance_id)

    async def fetch_snapshot() -> EnvironmentInstanceView:
        result = await module.query(query)
        value = result.on_match(lambda item: item, raise_application_error)
        return EnvironmentInstanceView.model_validate(value.model_dump())

    return await stream_progress_snapshots(
        request=request,
        fetch_snapshot=fetch_snapshot,
        terminal_statuses=frozenset({"ready", "failed", "deleted"}),
        last_event_id=last_event_id,
        resource_name="environment_instance",
    )
