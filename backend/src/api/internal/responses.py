"""Safe HTTP mapping for trusted Worker execution results."""

from fastapi import HTTPException

from api.internal.auth import NO_STORE_HEADERS
from backend_core.authorization.contracts import AuthorizationDenied
from backend_core.result import Result
from hub.application.shared.errors import HubApplicationError


def context_result[ContextT](result: Result[ContextT]) -> ContextT:
    if result.is_ok:
        return result.value
    error = result.failure.error
    if isinstance(error, AuthorizationDenied):
        status = 403
        detail = "Execution context is unavailable"
    elif isinstance(error, HubApplicationError):
        status = {
            "not_found": 404,
            "conflict": 409,
            "invalid": 422,
            "forbidden": 403,
            "unavailable": 503,
            "upstream_failure": 503,
            "internal": 503,
            "response_too_large": 502,
        }[error.kind]
        detail = error.message
    else:
        status = 503
        detail = "Execution context is temporarily unavailable"
    raise HTTPException(status_code=status, detail=detail, headers=NO_STORE_HEADERS)


def result_or_unavailable[ResultT](result: Result[ResultT], detail: str) -> ResultT:
    if result.is_ok:
        return result.value
    raise HTTPException(status_code=503, detail=detail, headers=NO_STORE_HEADERS)
