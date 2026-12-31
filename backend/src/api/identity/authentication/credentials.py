"""Cookie-based credential parsing for internal browser authentication."""

from fastapi import Request

from api.core.errors import APIError
from backend_core.authorization.contracts import SessionCredentials

BrowserCredentials = SessionCredentials

SESSION_COOKIE = "devops_session"
CSRF_HEADER = "X-CSRF-Token"


def browser_credentials(request: Request) -> BrowserCredentials:
    """Extract browser credentials; target project context belongs to Hub."""
    cookie = request.cookies.get(SESSION_COOKIE)
    if request.headers.get("authorization") is not None:
        raise APIError(401, "authentication_required", "Browser session is required")
    return BrowserCredentials(
        session_token=cookie,
        csrf_token=request.headers.get(CSRF_HEADER),
        csrf_required=request.method not in {"GET", "HEAD", "OPTIONS"},
        lock_session=request.method not in {"GET", "HEAD", "OPTIONS"},
    )


def require_cookie_session(credentials: BrowserCredentials) -> str:
    if not credentials.session_token:
        raise APIError(401, "authentication_required", "Browser session is required")
    return credentials.session_token


def require_browser_mutation(request: Request, allowed_origins: tuple[str, ...]) -> None:
    """Reject browser writes at the HTTP boundary before dispatching application work."""
    require_browser_origin(request, allowed_origins)
    if request.headers.get(CSRF_HEADER) is None:
        raise APIError(
            401,
            "authentication_rejected",
            "Credentials or browser session are invalid",
        )


def require_browser_origin(request: Request, allowed_origins: tuple[str, ...]) -> None:
    origin = request.headers.get("origin")
    allowed = {value.rstrip("/") for value in allowed_origins}
    if origin is None or origin.rstrip("/") not in allowed:
        raise APIError(
            401,
            "authentication_rejected",
            "Credentials or browser session are invalid",
        )
