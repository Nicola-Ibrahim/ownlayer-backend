"""Project-scoped workflow and deployment routes backed by GitHub Actions."""

from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from fastapi.sse import EventSourceResponse

from api.core.dependencies import ProjectCredentials
from api.core.errors import error_responses, raise_application_error
from api.core.sse import LastEventId, SnapshotFetcher, stream_progress_snapshots
from api.hub.delivery.schemas import (
    BuildView,
    ManagedDeploymentView,
)
from hub.application.delivery.builds.queries import (
    GetBuildQuery,
)
from hub.application.delivery.deployments.queries import (
    GetDeploymentQuery,
)
from hub.contracts import HubFacade

router = APIRouter()

_POLL_INTERVAL_SECONDS = 2.0
_HEARTBEAT_INTERVAL_SECONDS = 15.0


@router.get(
    "/deployments/{deployment_id}/events",
    operation_id="stream_deployment_events",
    response_class=StreamingResponse,
    response_model=None,
    responses={
        200: {
            "description": "Server-sent managed deployment status snapshots",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        },
        **error_responses(401, 403, 404, 422, 503),
    },
    summary="Stream managed deployment progress",
    description=(
        "Streams committed snapshots from the project and repository scoped Get query. "
        "Access is rechecked on every poll; reconnects may skip intermediate states."
    ),
)
@inject
async def stream_deployment_events(
    project_id: UUID,
    deployment_id: UUID,
    request: Request,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
    last_event_id: LastEventId = None,
) -> EventSourceResponse:
    query = GetDeploymentQuery(
        project_id=project_id,
        deployment_id=deployment_id,
    )

    async def fetch_snapshot() -> ManagedDeploymentView:
        result = await module.query(query)
        value = result.on_match(lambda item: item, raise_application_error)
        return ManagedDeploymentView.model_validate(value.model_dump())

    return await stream_delivery_progress(
        request=request,
        fetch_snapshot=fetch_snapshot,
        terminal_statuses=frozenset({"ready", "failed", "cancelled", "deleted"}),
        last_event_id=last_event_id,
        resource_name="deployment",
    )


@router.get(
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
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
    last_event_id: LastEventId = None,
) -> EventSourceResponse:
    query = GetBuildQuery(project_id=project_id, build_id=build_id)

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


async def stream_delivery_progress(
    *,
    request: Request,
    fetch_snapshot: SnapshotFetcher,
    terminal_statuses: frozenset[str],
    last_event_id: str | None,
    resource_name: str,
) -> EventSourceResponse:
    """Configure shared snapshot transport for build and deployment Get queries."""
    return await stream_progress_snapshots(
        request=request,
        fetch_snapshot=fetch_snapshot,
        terminal_statuses=terminal_statuses,
        last_event_id=last_event_id,
        resource_name=resource_name,
        poll_interval_seconds=_POLL_INTERVAL_SECONDS,
        heartbeat_interval_seconds=_HEARTBEAT_INTERVAL_SECONDS,
        timeout_seconds=15 * 60,
    )
