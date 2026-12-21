"""Project-scoped workflow and deployment routes backed by GitHub Actions."""

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Header, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from api.core.dependencies import ProjectCredentials
from api.core.errors import error_responses, raise_application_error
from api.hub.delivery.schemas import (
    BuildView,
    ManagedDeploymentView,
)
from hub.application.delivery.builds.queries import (
    GetBuildQuery,
)
from hub.application.delivery.deployments.queries import (
    GetManagedDeploymentQuery,
)
from hub.contracts import HubFacade

router = APIRouter()

_MAX_STREAM_SECONDS = 15 * 60
_POLL_INTERVAL_SECONDS = 1.0


@router.get(
    "/projects/{project_id}/repositories/{repository_id}/managed-deployments/{deployment_id}/events",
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
async def managed_deployment_events(
    project_id: UUID,
    repository_id: UUID,
    deployment_id: UUID,
    request: Request,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    query = GetManagedDeploymentQuery(
        project_id=project_id,
        repository_id=repository_id,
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
    "/projects/{project_id}/repositories/{repository_id}/builds/{build_id}/events",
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
async def build_events(
    project_id: UUID,
    repository_id: UUID,
    build_id: UUID,
    request: Request,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    query = GetBuildQuery(project_id=project_id, repository_id=repository_id, build_id=build_id)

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
    fetch_snapshot: Callable[[], Awaitable[BaseModel]],
    terminal_statuses: frozenset[str],
    last_event_id: str | None,
    resource_name: str,
) -> StreamingResponse:
    """Stream authorized snapshots; the callback executes the scoped Get query per poll."""
    await fetch_snapshot()

    async def stream() -> AsyncIterator[str]:
        previous_revision = last_event_id
        deadline = asyncio.get_running_loop().time() + _MAX_STREAM_SECONDS

        while asyncio.get_running_loop().time() < deadline:
            if await request.is_disconnected():
                return

            snapshot = await fetch_snapshot()
            payload = snapshot.model_dump(mode="json")
            revision = _snapshot_revision(payload)
            status_value = payload.get("status")
            if not isinstance(status_value, str):
                raise ValueError("Delivery progress snapshot has no status.")

            if revision != previous_revision:
                event_name = (
                    f"{resource_name}.terminal"
                    if status_value in terminal_statuses
                    else f"{resource_name}.snapshot"
                )
                yield _sse_event(event_name, revision, payload)
                previous_revision = revision

            if status_value in terminal_statuses:
                return

            yield ": keep-alive\n\n"
            await asyncio.sleep(_POLL_INTERVAL_SECONDS)

        yield _sse_event(
            "stream.timeout",
            _snapshot_revision({"resource": resource_name, "at": datetime.now(UTC).isoformat()}),
            {"resource": resource_name},
        )

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


def _snapshot_revision(payload: dict[str, object]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _sse_event(event: str, event_id: str, payload: dict[str, object]) -> str:
    data = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return f"id: {event_id}\nevent: {event}\ndata: {data}\n\n"
