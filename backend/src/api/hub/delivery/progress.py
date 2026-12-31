"""Shared streaming transport for build and deployment progress."""

from fastapi import Request
from fastapi.sse import EventSourceResponse

from api.core.sse import SnapshotFetcher, stream_progress_snapshots

_POLL_INTERVAL_SECONDS = 2.0
_HEARTBEAT_INTERVAL_SECONDS = 15.0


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
