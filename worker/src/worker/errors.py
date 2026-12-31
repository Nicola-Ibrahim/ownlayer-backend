"""Expected failures reported by Worker execution and provider operations."""

from typing import Literal

WorkerFailureKind = Literal[
    "not_found",
    "conflict",
    "invalid",
    "unavailable",
    "upstream_failure",
    "forbidden",
    "response_too_large",
    "internal",
]


class WorkerFailure(Exception):
    """Safe execution failure with stable retry classification."""

    def __init__(self, code: str, message: str, *, kind: WorkerFailureKind) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.kind = kind
