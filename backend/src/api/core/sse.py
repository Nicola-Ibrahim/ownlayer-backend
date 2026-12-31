"""Shared transport for authenticated progress snapshot streams."""

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Header, Request
from fastapi.sse import EventSourceResponse, format_sse_event
from pydantic import BaseModel

from api.core.errors import APIError

type SnapshotFetcher = Callable[[], Awaitable[BaseModel]]
type SnapshotWaiter = Callable[[float], Awaitable[BaseModel | None]]
type SnapshotCloser = Callable[[], Awaitable[None]]
type LastEventId = Annotated[
    str | None,
    Header(
        alias="Last-Event-ID",
        max_length=64,
        pattern=r"^[0-9a-f]{64}$",
        description=(
            "Opaque event revision from the previous stream response. Send this on reconnect "
            "to avoid replaying the same snapshot; intermediate states may be skipped."
        ),
    ),
]


def progress_urls(
    request: Request,
    *,
    status_route_name: str,
    events_route_name: str,
    path_parameters: dict[str, str | int | object],
) -> tuple[str, str]:
    """Build status and event links from registered FastAPI route names."""
    status_url = str(request.app.url_path_for(status_route_name, **path_parameters))
    events_url = str(request.app.url_path_for(events_route_name, **path_parameters))
    return status_url, events_url


async def stream_progress_snapshots(
    *,
    request: Request,
    fetch_snapshot: SnapshotFetcher,
    terminal_statuses: frozenset[str],
    resource_name: str,
    last_event_id: str | None,
    wait_for_snapshot: SnapshotWaiter | None = None,
    close_updates: SnapshotCloser | None = None,
    poll_interval_seconds: float = 2.0,
    heartbeat_interval_seconds: float = 15.0,
    timeout_seconds: float = 15 * 60,
) -> EventSourceResponse:
    """Stream authorized current-state snapshots without retaining database transactions.

    The initial read runs before the response starts so not-found and authorization
    errors retain normal HTTP translation. Subsequent expected API errors close the
    stream without exposing data after access has been revoked.
    """
    if poll_interval_seconds <= 0 or heartbeat_interval_seconds <= 0 or timeout_seconds <= 0:
        raise ValueError("SSE intervals and timeout must be positive")

    try:
        initial_snapshot = await fetch_snapshot()
    except BaseException:
        if close_updates is not None:
            await close_updates()
        raise

    async def events() -> AsyncIterator[str]:
        previous_revision = last_event_id
        snapshot = initial_snapshot
        started_at = asyncio.get_running_loop().time()
        deadline = started_at + timeout_seconds
        next_heartbeat = started_at + heartbeat_interval_seconds

        try:
            while True:
                if await request.is_disconnected():
                    return

                payload = snapshot.model_dump(mode="json")
                revision = snapshot_revision(payload)
                status = payload.get("status")
                if not isinstance(status, str):
                    raise ValueError("Progress snapshot has no string status")

                if revision != previous_revision:
                    event = (
                        f"{resource_name}.terminal"
                        if status in terminal_statuses
                        else (f"{resource_name}.snapshot")
                    )
                    yield serialize_event(event, revision, payload)
                    previous_revision = revision

                if status in terminal_statuses:
                    return

                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    break

                wait_seconds = min(poll_interval_seconds, remaining)
                try:
                    if wait_for_snapshot is None:
                        await asyncio.sleep(wait_seconds)
                        snapshot = await fetch_snapshot()
                    else:
                        snapshot = await wait_for_snapshot(wait_seconds) or await fetch_snapshot()
                except APIError:
                    return

                if await request.is_disconnected():
                    return
                now = asyncio.get_running_loop().time()
                if now >= next_heartbeat:
                    yield format_sse_event(comment="keep-alive").decode("utf-8")
                    next_heartbeat = now + heartbeat_interval_seconds

            payload = {"resource": resource_name}
            revision = snapshot_revision(
                {"resource": resource_name, "timeout_at": datetime.now(UTC).isoformat()}
            )
            yield serialize_event("stream.timeout", revision, payload)
        finally:
            if close_updates is not None:
                await close_updates()

    return EventSourceResponse(
        events(),
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


def snapshot_revision(payload: dict[str, object]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def serialize_event(event: str, event_id: str, payload: dict[str, object]) -> str:
    data = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return format_sse_event(data_str=data, event=event, id=event_id).decode("utf-8")
