import asyncio
from collections.abc import AsyncIterator

import pytest
from fastapi import HTTPException
from pydantic import BaseModel

from api.hub.delivery.progress import stream_delivery_progress


class Snapshot(BaseModel):
    status: str
    revision: int


class ConnectedRequest:
    async def is_disconnected(self) -> bool:
        return False


def collect(body: AsyncIterator[str]) -> list[str]:
    async def run() -> list[str]:
        return [part async for part in body]

    return asyncio.run(run())


def test_stream_preflights_scoped_read_before_response() -> None:
    calls = 0

    async def fetch() -> Snapshot:
        nonlocal calls
        calls += 1
        return Snapshot(status="succeeded", revision=2)

    response = asyncio.run(
        stream_delivery_progress(
            request=ConnectedRequest(),  # type: ignore[arg-type]
            fetch_snapshot=fetch,
            terminal_statuses=frozenset({"succeeded", "failed", "cancelled"}),
            last_event_id=None,
            resource_name="build",
        )
    )
    assert response.media_type == "text/event-stream"
    assert response.headers["cache-control"] == "no-cache, no-transform"
    assert calls == 1  # Preflight verifies authorization and existence before stream headers.


def test_stream_returns_scoped_query_error_before_starting_response() -> None:
    async def reject() -> Snapshot:
        raise HTTPException(status_code=403)

    with pytest.raises(HTTPException) as error:
        asyncio.run(
            stream_delivery_progress(
                request=ConnectedRequest(),  # type: ignore[arg-type]
                fetch_snapshot=reject,
                terminal_statuses=frozenset({"succeeded", "failed", "cancelled"}),
                last_event_id=None,
                resource_name="build",
            )
        )

    assert error.value.status_code == 403


def test_delivery_stream_rechecks_and_emits_each_distinct_snapshot(monkeypatch) -> None:
    import api.hub.delivery.progress as progress

    monkeypatch.setattr(progress, "_POLL_INTERVAL_SECONDS", 0.001)
    snapshots = iter(
        (
            Snapshot(status="queued", revision=1),
            Snapshot(status="queued", revision=1),
            Snapshot(status="failed", revision=2),
        )
    )
    calls = 0

    async def fetch() -> Snapshot:
        nonlocal calls
        calls += 1
        return next(snapshots)

    response = asyncio.run(
        stream_delivery_progress(
            request=ConnectedRequest(),  # type: ignore[arg-type]
            fetch_snapshot=fetch,
            terminal_statuses=frozenset({"succeeded", "failed", "cancelled"}),
            last_event_id=None,
            resource_name="build",
        )
    )
    events = [event for event in collect(response.body_iterator) if not event.startswith(":")]

    assert calls == 3  # Preflight plus one scoped query for each emitted snapshot.
    assert len(events) == 2
    assert "event: build.snapshot" in events[0]
    assert '"status":"queued"' in events[0]
    assert "event: build.terminal" in events[1]
    assert '"status":"failed"' in events[1]


def test_last_event_id_suppresses_duplicate_terminal_snapshot() -> None:
    import hashlib
    import json

    payload = {"status": "ready", "revision": 4}
    revision = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()

    async def fetch() -> Snapshot:
        return Snapshot(**payload)

    response = asyncio.run(
        stream_delivery_progress(
            request=ConnectedRequest(),  # type: ignore[arg-type]
            fetch_snapshot=fetch,
            terminal_statuses=frozenset({"ready", "failed", "cancelled", "deleted"}),
            last_event_id=revision,
            resource_name="deployment",
        )
    )

    assert collect(response.body_iterator) == []
