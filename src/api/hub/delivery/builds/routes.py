"""Project-scoped workflow and deployment routes backed by GitHub Actions."""

from typing import Annotated
from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Header, Request, Response, status
from fastapi.responses import StreamingResponse
from fastapi.sse import EventSourceResponse

from api.core.dependencies import Credentials
from api.core.errors import error_responses, raise_application_error
from api.core.pagination import (
    PageCursor,
    PageLimit,
    decode_cursor,
    encode_cursor,
    parse_cursor_timestamp,
)
from api.core.sse import LastEventId, progress_urls
from api.hub.delivery.builds.schemas import (
    BuildAcceptedView,
    BuildActionView,
    BuildLogsView,
    BuildPage,
    BuildRequest,
    BuildView,
)
from api.hub.delivery.progress import stream_delivery_progress
from hub.application.delivery.image_builds.cancel_image_build import CancelImageBuildCommand
from hub.application.delivery.image_builds.get_image_build import GetImageBuildQuery
from hub.application.delivery.image_builds.get_image_build_logs import GetImageBuildLogsQuery
from hub.application.delivery.image_builds.list_image_builds import ListImageBuildsQuery
from hub.application.delivery.image_builds.request_image_build import RequestImageBuildCommand
from hub.application.delivery.image_builds.retry_image_build import RetryImageBuildCommand
from hub.contracts import HubFacade

router = APIRouter()
progress_router = APIRouter()


@router.get(
    "/builds",
    operation_id="list_builds",
    response_model=BuildPage,
    responses=error_responses(401, 403, 404, 422, 503),
)
@inject
async def list_builds(
    project_id: UUID,
    repository_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    limit: PageLimit = 50,
    cursor: PageCursor = None,
) -> BuildPage:
    after = decode_cursor(cursor, parse_cursor_timestamp, UUID)
    query = ListImageBuildsQuery(
        project_id=project_id,
        repository_id=repository_id,
        limit=limit,
        after=(after[0], after[1]) if after else None,
    )
    result = await module.query(query)
    return result.on_match(
        lambda value: BuildPage(
            items=[BuildView.model_validate(item.model_dump()) for item in value.items],
            next_cursor=(
                encode_cursor(value.items[-1].created_at.isoformat(), str(value.items[-1].id))
                if value.has_more and value.items
                else None
            ),
        ),
        raise_application_error,
    )


@router.get(
    "/builds/{build_id}",
    operation_id="get_build",
    response_model=BuildView,
    responses=error_responses(401, 403, 404, 422, 503),
)
@inject
async def get_build(
    project_id: UUID,
    build_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> BuildView:
    query = GetImageBuildQuery(
        project_id=project_id,
        build_id=build_id,
    )
    result = await module.query(query)
    return result.on_match(
        lambda value: BuildView.model_validate(value.model_dump()), raise_application_error
    )


@router.get(
    "/builds/{build_id}/logs",
    operation_id="get_build_logs",
    response_model=BuildLogsView,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def get_build_logs(
    project_id: UUID,
    build_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> BuildLogsView:
    query = GetImageBuildLogsQuery(
        project_id=project_id,
        build_id=build_id,
    )
    result = await module.query(query)
    return result.on_match(
        lambda value: BuildLogsView.model_validate(value.model_dump()), raise_application_error
    )


@router.post(
    "/builds/{build_id}/cancel",
    operation_id="cancel_build",
    response_model=BuildActionView,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **error_responses(401, 403, 404, 409, 422, 503),
        202: {"headers": {"Location": {"schema": {"type": "string"}}}},
    },
)
@inject
async def cancel_build(
    project_id: UUID,
    build_id: UUID,
    request: Request,
    response: Response,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> BuildActionView:
    command = CancelImageBuildCommand(
        project_id=project_id,
        build_id=build_id,
    )
    result = await module.execute(command)
    value = result.on_match(lambda item: item, raise_application_error)
    status_url, events_url = progress_urls(
        request,
        status_route_name="get_build",
        events_route_name="stream_build_events",
        path_parameters={"project_id": project_id, "build_id": build_id},
    )
    response.headers["Location"] = status_url
    return BuildActionView(**value.model_dump(), status_url=status_url, events_url=events_url)


@router.post(
    "/builds/{build_id}/retry",
    operation_id="retry_build",
    response_model=BuildActionView,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **error_responses(401, 403, 404, 409, 422, 503),
        202: {"headers": {"Location": {"schema": {"type": "string"}}}},
    },
)
@inject
async def retry_build(
    project_id: UUID,
    build_id: UUID,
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
) -> BuildActionView:
    command = RetryImageBuildCommand(
        project_id=project_id,
        build_id=build_id,
        idempotency_key=idempotency_key,
    )
    result = await module.execute(command)
    value = result.on_match(lambda item: item, raise_application_error)
    status_url, events_url = progress_urls(
        request,
        status_route_name="get_build",
        events_route_name="stream_build_events",
        path_parameters={"project_id": project_id, "build_id": build_id},
    )
    response.headers["Location"] = status_url
    return BuildActionView(**value.model_dump(), status_url=status_url, events_url=events_url)


@router.post(
    "/builds",
    operation_id="request_build",
    response_model=BuildAcceptedView,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **error_responses(401, 403, 404, 422, 503),
        202: {"headers": {"Location": {"schema": {"type": "string"}}}},
    },
)
@inject
async def request_build(
    project_id: UUID,
    body: BuildRequest,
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
) -> BuildAcceptedView:
    command = RequestImageBuildCommand(
        project_id=project_id,
        repository_id=body.repository_id,
        service_id=body.service_id,
        source_commit_sha=body.source_commit_sha,
        dockerfile_path=body.dockerfile_path,
        build_context=body.build_context,
        architecture=body.architecture,
        idempotency_key=idempotency_key,
    )
    result = await module.execute(command)
    value = result.on_match(lambda item: item, raise_application_error)
    status_url, events_url = progress_urls(
        request,
        status_route_name="get_build",
        events_route_name="stream_build_events",
        path_parameters={"project_id": project_id, "build_id": value.build_id},
    )
    response.headers["Location"] = status_url
    return BuildAcceptedView(**value.model_dump(), status_url=status_url, events_url=events_url)


@progress_router.get(
    "/builds/{build_id}/events",
    operation_id="stream_build_events",
    response_class=StreamingResponse,
    response_model=None,
    responses={
        200: {
            "description": "Server-sent build status snapshots",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        },
        **error_responses(401, 403, 404, 422, 503),
    },
    summary="Stream build progress",
    description=(
        "Streams committed snapshots from the project and repository scoped Get query. "
        "Access is rechecked on every poll; reconnects may skip intermediate states."
    ),
)
@inject
async def stream_build_events(
    project_id: UUID,
    build_id: UUID,
    request: Request,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    last_event_id: LastEventId = None,
) -> EventSourceResponse:
    query = GetImageBuildQuery(project_id=project_id, build_id=build_id)

    async def fetch_snapshot() -> BuildView:
        result = await module.query(query)
        value = result.on_match(lambda item: item, raise_application_error)
        return BuildView.model_validate(value.model_dump())

    return await stream_delivery_progress(
        request=request,
        fetch_snapshot=fetch_snapshot,
        terminal_statuses=frozenset({"succeeded", "failed", "cancelled"}),
        last_event_id=last_event_id,
        resource_name="build",
    )
