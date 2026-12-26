from collections.abc import Mapping
from typing import Any, Never

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from api.core.schemas import ErrorResponse, ValidationDetail
from hub.application.shared.errors import HubApplicationError, HubFailureKind
from hub.domain.errors import DomainError
from identity.application.shared.errors import IdentityUnavailable
from identity.contracts import IdentityServiceUnavailable
from identity.domain.errors import AuthenticationRejected, IdentityValidationError
from shared.authorization.interfaces import (
    AuthenticationRequired,
    AuthorizationDenied,
    AuthorizationUnavailable,
)
from shared.db.errors import (
    DatabaseCheckViolation,
    DatabaseConcurrencyConflict,
    DatabaseFailure,
    DatabaseForeignKeyViolation,
    DatabaseIntegrityViolation,
    DatabaseUnavailable,
    DatabaseUniqueViolation,
)
from shared.result import Failure

APPLICATION_ERRORS = (
    AuthenticationRejected,
    HubApplicationError,
    IdentityUnavailable,
    IdentityServiceUnavailable,
    AuthorizationDenied,
    AuthorizationUnavailable,
    IdentityValidationError,
    AuthenticationRequired,
    DomainError,
    DatabaseFailure,
)


class APIError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


HUB_FAILURE_STATUS: dict[HubFailureKind, int] = {
    "not_found": 404,
    "conflict": 409,
    "invalid": 422,
    "unavailable": 503,
    "upstream_failure": 502,
    "forbidden": 403,
    "response_too_large": 413,
    "internal": 500,
}


def error_response(
    request: Request,
    status: int,
    code: str,
    message: str,
    *,
    headers: Mapping[str, str] | None = None,
    details: list[ValidationDetail] | None = None,
) -> JSONResponse:
    response_headers = {"cache-control": "no-store"}
    if headers:
        response_headers.update({name.lower(): value for name, value in headers.items()})
    content: dict[str, Any] = {
        "code": code,
        "message": message,
        "request_id": request.state.request_id,
    }
    if details:
        content["details"] = [detail.model_dump() for detail in details]
    return JSONResponse(
        status_code=status,
        content=content,
        headers=response_headers,
    )


async def handle_api_error(request: Request, exc: APIError) -> JSONResponse:
    return error_response(request, exc.status, exc.code, exc.message)


async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    details = [
        ValidationDetail(
            # Unknown property names can be user input. Include only the parameter
            # source and declared field, omitting deeper mapping keys and values.
            location=list(error["loc"][: 1 if error["type"] == "extra_forbidden" else 2]),
            code=error["type"],
        )
        for error in exc.errors()[:20]
    ]
    return error_response(
        request, 422, "invalid_request", "Request validation failed", details=details
    )


def error_responses(*statuses: int) -> dict[int | str, dict[str, Any]]:
    descriptions = {
        400: "The request or pagination cursor is malformed.",
        401: "Authentication is missing or invalid.",
        403: "The authenticated user is not permitted to perform this operation.",
        404: "The requested resource was not found or is not visible in this scope.",
        409: "The request conflicts with current state, revision, or idempotency data.",
        413: "The request content exceeds the supported size.",
        422: "The request content is valid JSON but cannot be processed as submitted.",
        429: "The request rate limit has been exceeded.",
        502: "An upstream provider returned an unusable response.",
        503: "A required application or provider dependency is unavailable.",
    }
    return {
        status: {
            "model": ErrorResponse,
            "description": descriptions.get(status, "The request could not be completed."),
        }
        for status in statuses
    }


def application_error(exc: Exception) -> APIError:
    match exc:
        case HubApplicationError():
            return APIError(HUB_FAILURE_STATUS[exc.kind], exc.code, exc.message)
        case AuthorizationDenied():
            return APIError(403, exc.code, exc.message)
        case AuthenticationRejected():
            return APIError(401, exc.code, exc.message)
        case AuthenticationRequired():
            return APIError(401, "authentication_required", "A valid browser session is required")
        case IdentityUnavailable() | IdentityServiceUnavailable():
            return APIError(503, exc.code, exc.message)
        case DatabaseUnavailable():
            return APIError(503, exc.code, exc.message)
        case (
            DatabaseConcurrencyConflict()
            | DatabaseUniqueViolation()
            | DatabaseForeignKeyViolation()
            | DatabaseCheckViolation()
            | DatabaseIntegrityViolation()
        ):
            return APIError(409, exc.code, exc.message)
        case DatabaseFailure():
            return APIError(500, "internal_error", "The request could not be completed")
        case AuthorizationUnavailable():
            return APIError(
                503, "authorization_unavailable", "Authorization is temporarily unavailable"
            )
        case IdentityValidationError() | DomainError():
            return APIError(422, exc.code, exc.message)
        case _:
            raise exc


def raise_application_error(failure: Failure) -> Never:
    raise application_error(failure.error) from failure.error


async def handle_application_error(request: Request, exc: Exception) -> JSONResponse:
    return await handle_api_error(request, application_error(exc))
