"""Private per-request credentials; never included in responses or logs."""

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import Request, Security
from fastapi.security import APIKeyCookie

from api.core.errors import APIError
from api.identity.authentication.credentials import (
    SESSION_COOKIE,
    BrowserCredentials,
    browser_credentials,
    require_browser_mutation,
    require_browser_origin,
    require_cookie_session,
)
from api.settings.config import BrowserCookiePolicy
from backend_core.authorization.contracts import RequestCredentials
from identity.application.interfaces.session_tokens import SessionTokenVerifier

type RequestIdentity = BrowserCredentials

_browser_session_security = APIKeyCookie(
    name=SESSION_COOKIE,
    scheme_name="BrowserSession",
    auto_error=False,
)


@inject
async def request_identity(
    request: Request,
    cookie_policy: FromDishka[BrowserCookiePolicy],
    request_credentials: FromDishka[RequestCredentials],
    token_verifier: FromDishka[SessionTokenVerifier],
    _session_cookie: str | None = Security(_browser_session_security),
) -> RequestIdentity:
    browser = browser_credentials(request)
    if browser.csrf_required:
        if request.url.path == "/api/v1/me/browser/csrf":
            require_browser_origin(request, cookie_policy.allowed_origins)
        else:
            require_browser_mutation(request, cookie_policy.allowed_origins)
    request_credentials.identity = browser
    _establish_signed_principal(browser, request_credentials, token_verifier)
    return browser


@inject
async def browser_request_identity(
    request: Request,
    cookie_policy: FromDishka[BrowserCookiePolicy],
    request_credentials: FromDishka[RequestCredentials],
    token_verifier: FromDishka[SessionTokenVerifier],
    _session_cookie: str | None = Security(_browser_session_security),
) -> BrowserCredentials:
    """Cookie-only authentication for browser routes with no bearer security scheme."""
    credentials = browser_credentials(request)
    require_cookie_session(credentials)
    if credentials.csrf_required:
        require_browser_origin(request, cookie_policy.allowed_origins)
    request_credentials.identity = credentials
    _establish_signed_principal(credentials, request_credentials, token_verifier)
    return credentials


def _establish_signed_principal(
    credentials: BrowserCredentials,
    request_credentials: RequestCredentials,
    token_verifier: SessionTokenVerifier,
) -> None:
    token = credentials.session_token
    if token is None:
        return
    signed_principal = token_verifier.principal(token)
    if signed_principal is None:
        raise APIError(401, "authentication_rejected", "Credentials or browser session are invalid")
    user_id, session_id = signed_principal
    request_credentials.principal_user_id = user_id
    request_credentials.principal_session_id = session_id
