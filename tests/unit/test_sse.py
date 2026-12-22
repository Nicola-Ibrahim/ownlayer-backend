import asyncio
from collections.abc import AsyncIterator

import pytest
from fastapi import HTTPException
from pydantic import BaseModel

from api.core.errors import APIError
from api.core.sse import snapshot_revision, stream_progress_snapshots


class Snapshot(BaseModel):
    status: str
    revision: int


class ConnectedRequest:
    def __init__(self, *, disconnected: bool = False) -> None:
        self.disconnected = disconnected

    async def is_disconnected(self) -> bool:
        return self.disconnected


def collect(body: AsyncIterator[str]) -> list[str]:
    async def run() -> list[str]:
        return [event async for event in body]

    return asyncio.run(run())


def test_stream_emits_initial_and_terminal_snapshot_then_closes() -> None:
    snapshots = iter(
        (Snapshot(status="running", revision=1), Snapshot(status="succeeded", revision=2))
    )
    calls = 0

    async def fetch() -> Snapshot:
        nonlocal calls
        calls += 1
        return next(snapshots)

    response = asyncio.run(
        stream_progress_snapshots(
            request=ConnectedRequest(),  # type: ignore[arg-type]
            fetch_snapshot=fetch,
            terminal_statuses=frozenset({"succeeded", "failed", "cancelled"}),
            resource_name="source_preparation",
            last_event_id=None,
            poll_interval_seconds=0.001,
        )
    )

    events = [event for event in collect(response.body_iterator) if not event.startswith(":")]
    assert calls == 2
    assert len(events) == 2
    assert "event: source_preparation.snapshot" in events[0]
    assert "event: source_preparation.terminal" in events[1]


def test_last_event_id_suppresses_duplicate_snapshot_but_not_new_state() -> None:
    initial = Snapshot(status="running", revision=1)
    revision = snapshot_revision(initial.model_dump(mode="json"))
    snapshots = iter(
        (Snapshot(status="running", revision=1), Snapshot(status="failed", revision=2))
    )

    async def fetch() -> Snapshot:
        return next(snapshots)

    response = asyncio.run(
        stream_progress_snapshots(
            request=ConnectedRequest(),  # type: ignore[arg-type]
            fetch_snapshot=fetch,
            terminal_statuses=frozenset({"succeeded", "failed", "cancelled"}),
            resource_name="deployment",
            last_event_id=revision,
            poll_interval_seconds=0.001,
        )
    )

    events = collect(response.body_iterator)
    assert len(events) == 1
    assert "event: deployment.terminal" in events[0]
    assert '"status":"failed"' in events[0]


def test_heartbeat_is_emitted_for_an_unchanged_snapshot() -> None:
    calls = 0

    async def fetch() -> Snapshot:
        nonlocal calls
        calls += 1
        if calls < 3:
            return Snapshot(status="running", revision=1)
        return Snapshot(status="succeeded", revision=2)

    async def run() -> list[str]:
        response = await stream_progress_snapshots(
            request=ConnectedRequest(),  # type: ignore[arg-type]
            fetch_snapshot=fetch,
            terminal_statuses=frozenset({"succeeded"}),
            resource_name="build",
            last_event_id=None,
            poll_interval_seconds=0.001,
            heartbeat_interval_seconds=0.0015,
        )
        return [event async for event in response.body_iterator]

    events = asyncio.run(run())
    assert events[0].startswith("event: build.snapshot")
    assert ": keep-alive\n\n" in events
    assert "event: build.terminal" in events[-1]
    assert all(
        event.startswith(("event: build.snapshot", "event: build.terminal"))
        or event == ": keep-alive\n\n"
        for event in events
    )


def test_concurrent_streams_keep_their_snapshots_and_lifecycles_independent() -> None:
    async def run_one(resource_name: str, final_status: str) -> list[str]:
        async def fetch() -> Snapshot:
            return Snapshot(status=final_status, revision=1)

        response = await stream_progress_snapshots(
            request=ConnectedRequest(),  # type: ignore[arg-type]
            fetch_snapshot=fetch,
            terminal_statuses=frozenset({"succeeded", "failed"}),
            resource_name=resource_name,
            last_event_id=None,
        )
        return [event async for event in response.body_iterator]

    async def run() -> tuple[list[str], list[str]]:
        return await asyncio.gather(
            run_one("build", "succeeded"),
            run_one("deployment", "failed"),
        )

    build_events, deployment_events = asyncio.run(run())
    assert len(build_events) == len(deployment_events) == 1
    assert "event: build.terminal" in build_events[0]
    assert '"status":"succeeded"' in build_events[0]
    assert "event: deployment.terminal" in deployment_events[0]
    assert '"status":"failed"' in deployment_events[0]


def test_stream_closes_without_data_when_authorization_is_revoked() -> None:
    calls = 0

    async def fetch() -> Snapshot:
        nonlocal calls
        calls += 1
        if calls > 1:
            raise APIError(403, "authorization_denied", "Denied")
        return Snapshot(status="running", revision=1)

    response = asyncio.run(
        stream_progress_snapshots(
            request=ConnectedRequest(),  # type: ignore[arg-type]
            fetch_snapshot=fetch,
            terminal_statuses=frozenset({"succeeded", "failed", "cancelled"}),
            resource_name="build",
            last_event_id=None,
            poll_interval_seconds=0.001,
        )
    )

    events = collect(response.body_iterator)
    assert calls == 2
    assert len(events) == 1
    assert "event: build.snapshot" in events[0]


def test_initial_authorization_error_uses_http_error_before_stream_start() -> None:
    async def reject() -> Snapshot:
        raise HTTPException(status_code=403)

    with pytest.raises(HTTPException) as error:
        asyncio.run(
            stream_progress_snapshots(
                request=ConnectedRequest(),  # type: ignore[arg-type]
                fetch_snapshot=reject,
                terminal_statuses=frozenset({"succeeded"}),
                resource_name="operation",
                last_event_id=None,
            )
        )

    assert error.value.status_code == 403


def test_initial_query_error_closes_preopened_notification_listener() -> None:
    closed = False

    async def reject() -> Snapshot:
        raise APIError(404, "not_found", "Not found")

    async def close() -> None:
        nonlocal closed
        closed = True

    async def wait(_: float) -> None:
        return None

    with pytest.raises(APIError):
        asyncio.run(
            stream_progress_snapshots(
                request=ConnectedRequest(),  # type: ignore[arg-type]
                fetch_snapshot=reject,
                wait_for_snapshot=wait,
                close_updates=close,
                terminal_statuses=frozenset({"succeeded"}),
                resource_name="operation",
                last_event_id=None,
            )
        )

    assert closed


def test_timeout_and_disconnect_close_stream_and_updates() -> None:
    close_calls = 0

    async def fetch() -> Snapshot:
        return Snapshot(status="running", revision=1)

    async def close() -> None:
        nonlocal close_calls
        close_calls += 1

    response = asyncio.run(
        stream_progress_snapshots(
            request=ConnectedRequest(),  # type: ignore[arg-type]
            fetch_snapshot=fetch,
            terminal_statuses=frozenset({"succeeded"}),
            resource_name="terraform_run",
            last_event_id=None,
            poll_interval_seconds=0.001,
            timeout_seconds=0.002,
            close_updates=close,
        )
    )
    events = collect(response.body_iterator)
    assert "event: stream.timeout" in events[-1]
    assert close_calls == 1

    disconnected = asyncio.run(
        stream_progress_snapshots(
            request=ConnectedRequest(disconnected=True),  # type: ignore[arg-type]
            fetch_snapshot=fetch,
            terminal_statuses=frozenset({"succeeded"}),
            resource_name="operation",
            last_event_id=None,
        )
    )
    assert collect(disconnected.body_iterator) == []


def test_notification_waiter_uses_updates_and_closes() -> None:
    waits: list[float] = []
    closed = False
    snapshots = iter(
        (Snapshot(status="running", revision=1), Snapshot(status="cancelled", revision=2))
    )

    async def fetch() -> Snapshot:
        return next(snapshots)

    async def wait(timeout: float) -> Snapshot:
        nonlocal closed
        waits.append(timeout)
        return Snapshot(status="cancelled", revision=2)

    async def close() -> None:
        nonlocal closed
        closed = True

    response = asyncio.run(
        stream_progress_snapshots(
            request=ConnectedRequest(),  # type: ignore[arg-type]
            fetch_snapshot=fetch,
            wait_for_snapshot=wait,
            close_updates=close,
            terminal_statuses=frozenset({"succeeded", "failed", "cancelled"}),
            resource_name="operation",
            last_event_id=None,
        )
    )
    events = collect(response.body_iterator)
    assert len(events) == 2
    assert "event: operation.terminal" in events[-1]
    assert waits
    assert closed
