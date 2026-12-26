"""Stable request fingerprints for retryable delivery creation commands."""

import hashlib
import json

from pydantic import BaseModel

from hub.application.shared.errors import HubApplicationError


def delivery_request_fingerprint(command: BaseModel) -> str:
    payload = command.model_dump(mode="json", exclude={"idempotency_key"})
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def require_matching_fingerprint(actual: str, expected: str) -> None:
    if actual != expected:
        raise HubApplicationError(
            "idempotency_conflict",
            "Idempotency key was already used for a different request",
            kind="conflict",
        )
