import json
from typing import Any

from fastapi.sse import format_sse_event

from api.core.sse import serialize_event, snapshot_revision


def test_sse_snapshot_has_stable_revision_and_standard_frame() -> None:
    payload: dict[str, Any] = {"id": "operation-1", "status": "running"}

    first_revision = snapshot_revision(payload)
    second_revision = snapshot_revision({"status": "running", "id": "operation-1"})

    assert first_revision == second_revision
    assert serialize_event("operation.snapshot", first_revision, payload) == format_sse_event(
        data_str=json.dumps(payload, sort_keys=True, separators=(",", ":")),
        event="operation.snapshot",
        id=first_revision,
    ).decode("utf-8")


def test_sse_snapshot_revision_changes_when_committed_state_changes() -> None:
    running = snapshot_revision({"id": "operation-1", "status": "running"})
    complete = snapshot_revision({"id": "operation-1", "status": "succeeded"})

    assert running != complete
