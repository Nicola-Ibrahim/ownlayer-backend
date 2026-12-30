from uuid import UUID

from pydantic import BaseModel, ConfigDict


class Contract(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        from_attributes=True,
        hide_input_in_errors=True,
    )


class ValidationDetail(Contract):
    location: list[str | int]
    code: str


class ErrorResponse(Contract):
    model_config = ConfigDict(
        extra="forbid",
        hide_input_in_errors=True,
        json_schema_extra={
            "examples": [
                {
                    "code": "invalid_request",
                    "message": "Request validation failed",
                    "request_id": "d53f5c2e-39da-4a56-a9d5-573e7f27b8e4",
                    "details": [{"location": ["body", "name"], "code": "string_too_short"}],
                },
                {
                    "code": "forbidden",
                    "message": "Permission denied",
                    "request_id": "d53f5c2e-39da-4a56-a9d5-573e7f27b8e4",
                },
                {
                    "code": "idempotency_conflict",
                    "message": "Idempotency key was already used for a different request",
                    "request_id": "d53f5c2e-39da-4a56-a9d5-573e7f27b8e4",
                },
                {
                    "code": "revision_conflict",
                    "message": "Resource changed; refresh before retrying",
                    "request_id": "d53f5c2e-39da-4a56-a9d5-573e7f27b8e4",
                },
                {
                    "code": "invalid_cursor",
                    "message": "Pagination cursor is invalid",
                    "request_id": "d53f5c2e-39da-4a56-a9d5-573e7f27b8e4",
                },
            ]
        },
    )
    code: str
    message: str
    request_id: UUID
    details: list[ValidationDetail] | None = None
