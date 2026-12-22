"""Asynchronous operation progress routes."""

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Header, Request
from fastapi.responses import StreamingResponse

from api.core.dependencies import TargetCredentials
from api.core.errors import error_responses, raise_application_error
from api.hub.operations.schemas import OperationView
from hub.application.resources.get_operation import (
    GetOperationQuery,
)
from hub.contracts import HubFacade

router = APIRouter()

_MAX_STREAM_SECONDS = 15 * 60
_TERMINAL_OPERATION_STATUSES = {"succeeded", "failed", "cancelled"}


@router.get(
    "/operations/{operation_id}",
    response_model=OperationView,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
    tags=["operations"],
)
@inject
async def operation(
    operation_id: UUID, _credentials: TargetCredentials, module: FromDishka[HubFacade]
) -> OperationView:
    query = GetOperationQuery(operation_id=operation_id)
    result = await module.query(query)
    return result.on_match(
        lambda value: OperationView.model_validate(value.model_dump()), raise_application_error
    )


@router.get(
    "/operations/{operation_id}/events",
    response_class=StreamingResponse,
    response_model=None,
    responses={
        200: {
            "description": "Server-sent operation status events",
            "content": {
                "text/event-stream": {
                    "schema": {"type": "string"},
                    "examples": {
                        "snapshot": {
                            "summary": "Committed operation snapshot",
                            "value": (
                                "id: <revision>\\nevent: operation.snapshot\\n"
                                'data: {"operation_id":"...","status":"running"}\\n\\n'
                            ),
                        }
                    },
                }
            },
        },
        **error_responses(400, 401, 403, 404, 409, 422, 503),
    },
    tags=["operations"],
    summary="Stream committed operation status snapshots",
    description=(
        "Streams the latest committed operation snapshot and subsequent changes. "
        "Last-Event-ID suppresses a duplicate snapshot on reconnect. No event history is stored, "
        "so reconnecting can skip intermediate states. Access is checked on every poll."
    ),
)
@inject
async def operation_events(
    operation_id: UUID,
    request: Request,
    _credentials: TargetCredentials,
    module: FromDishka[HubFacade],
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    initial = await module.query(GetOperationQuery(operation_id=operation_id))
    initial.on_match(lambda value: value, raise_application_error)

    async def stream() -> AsyncIterator[str]:
        previous_revision = last_event_id
        deadline = asyncio.get_running_loop().time() + _MAX_STREAM_SECONDS

        async for result in module.stream_operation_progress(operation_id):
            if asyncio.get_running_loop().time() >= deadline or await request.is_disconnected():
                return

            details = result.on_match(lambda value: value, raise_application_error)
            snapshot = OperationView.model_validate(details)
            payload = snapshot.model_dump(mode="json")
            revision = _snapshot_revision(payload)

            if revision != previous_revision:
                event_name = (
                    "operation.terminal"
                    if snapshot.status in _TERMINAL_OPERATION_STATUSES
                    else "operation.snapshot"
                )
                yield _sse_event(event_name, revision, payload)
                previous_revision = revision

            if snapshot.status in _TERMINAL_OPERATION_STATUSES:
                return

            yield ": keep-alive\n\n"

        yield _sse_event(
            "stream.timeout",
            _snapshot_revision(
                {"operation_id": str(operation_id), "at": datetime.now(UTC).isoformat()}
            ),
            {"operation_id": str(operation_id)},
        )

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
        },
    )


def _snapshot_revision(payload: dict[str, object]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _sse_event(event: str, event_id: str, payload: dict[str, object]) -> str:
    data = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return f"id: {event_id}\nevent: {event}\ndata: {data}\n\n"
