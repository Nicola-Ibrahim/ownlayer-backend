"""Safe application-level authorization errors."""

from typing import Literal

HubFailureKind = Literal[
    "not_found",
    "conflict",
    "invalid",
    "unavailable",
    "upstream_failure",
    "forbidden",
    "response_too_large",
    "internal",
]


class HubApplicationError(Exception):
    """Expected Hub failure classified by business meaning, independent of HTTP."""

    def __init__(self, code: str, message: str, *, kind: HubFailureKind) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.kind = kind


def resource_not_found() -> HubApplicationError:
    return HubApplicationError("not_found", "Resource or project not found", kind="not_found")


def ledger_unavailable() -> HubApplicationError:
    return HubApplicationError(
        "platform_unavailable", "Platform database unavailable", kind="unavailable"
    )
