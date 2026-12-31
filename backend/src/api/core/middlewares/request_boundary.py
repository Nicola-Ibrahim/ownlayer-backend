import logging
from time import perf_counter
from uuid import uuid4

from fastapi import Request
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from api.core.errors import error_response

logger = logging.getLogger(__name__)


async def request_boundary(request: Request, call_next: RequestResponseEndpoint) -> Response:
    request.state.request_id = str(uuid4())
    started_at = perf_counter()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
    except Exception as exc:
        # Expected failures are mapped from application-owned exceptions in app.py.
        logger.error(
            "Unhandled API exception",
            extra={"request_id": request.state.request_id, "exception_type": type(exc).__name__},
        )
        response = error_response(request, 500, "internal_error", "An internal error occurred")
    response.headers["X-Request-ID"] = request.state.request_id
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    route = request.scope.get("route")
    route_path = getattr(route, "path", "<unmatched>")
    logger.info(
        "HTTP request completed",
        extra={
            "request_id": request.state.request_id,
            "method": request.method,
            "route": route_path,
            "status_code": status_code,
            "duration_ms": round((perf_counter() - started_at) * 1000, 3),
        },
    )
    return response
