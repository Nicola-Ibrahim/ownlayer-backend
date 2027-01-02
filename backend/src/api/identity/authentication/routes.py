"""Browser login and logout routes."""

from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Header, Request, Response

from api.core.dependencies import BrowserIdentity
from api.core.errors import APIError, error_responses, raise_application_error
from api.identity.authentication.credentials import (
    CSRF_HEADER,
    SESSION_COOKIE,
    require_browser_origin,
)
from api.identity.authentication.login_rate_limit import login_request_rate_limiter
from api.identity.authentication.schemas import (
    BetaInvitationAcceptanceRequest,
    LoginRequest,
    LoginResponse,
    LogoutAllResponse,
)
from api.identity.schemas import BrowserPrincipalResponse
from api.settings.config import BrowserCookiePolicy
from identity.application.authentication.login import (
    LoginCommand,
    LoginRejectedOutcome,
    LoginResult,
)
from identity.application.authentication.logout import LogoutCommand
from identity.application.sessions.revoke_all_sessions import RevokeAllSessionsCommand
from identity.application.users.accept_beta_invitation import (
    AcceptBetaInvitationCommand,
    AcceptBetaInvitationResult,
)
from identity.domain.errors import SessionAuthenticationRejected
from identity.infra.facade import IdentityFacade

standalone_router = APIRouter()
router = APIRouter()


@standalone_router.post(
    "/auth/beta-invitations/accept",
    tags=["identity"],
    responses=error_responses(400, 401, 409, 422, 429, 503),
)
@inject
async def accept_beta_invitation(
    body: BetaInvitationAcceptanceRequest,
    request: Request,
    module: FromDishka[IdentityFacade],
) -> AcceptBetaInvitationResult:
    peer = request.client.host if request.client is not None else None
    with login_request_rate_limiter.admit(peer) as allowed:
        if not allowed:
            raise APIError(429, "login_rate_limited", "Too many requests. Try again later.")
        command = AcceptBetaInvitationCommand(secret=body.secret, password=body.password)
        result = await module.execute(command)
    return result.on_match(lambda value: value, raise_application_error)


@standalone_router.post(
    "/auth/login", tags=["identity"], responses=error_responses(401, 422, 429, 503)
)
@inject
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    module: FromDishka[IdentityFacade],
    cookie_policy: FromDishka[BrowserCookiePolicy],
) -> LoginResponse:
    require_browser_origin(request, cookie_policy.allowed_origins)
    peer = request.client.host if request.client is not None else None
    with login_request_rate_limiter.admit(peer) as allowed:
        if not allowed:
            raise APIError(429, "login_rate_limited", "Too many login requests. Try again later.")
        command = LoginCommand(username=body.username, password=body.password)
        result = await module.execute(command)

    def login_response(
        value: LoginResult | LoginRejectedOutcome,
    ) -> tuple[LoginResponse, LoginResult]:
        if isinstance(value, LoginRejectedOutcome):
            raise SessionAuthenticationRejected()
        return (
            LoginResponse(
                csrf_token=value.csrf_token,
                principal=BrowserPrincipalResponse(
                    user_id=value.principal.user_id,
                    session_id=value.principal.session_id,
                ),
                absolute_expires_at=value.absolute_expires_at,
            ),
            value,
        )

    view, session = result.on_match(login_response, raise_application_error)
    response.set_cookie(
        SESSION_COOKIE,
        session.session_token,
        httponly=True,
        secure=cookie_policy.secure,
        samesite="lax",
        path="/api/v1",
        max_age=8 * 60 * 60,
    )
    response.headers["Cache-Control"] = "no-store"
    return view


@router.post(
    "/auth/logout",
    status_code=204,
    tags=["identity"],
    responses=error_responses(400, 401, 403, 422, 503),
)
@inject
async def logout(
    credentials: BrowserIdentity,
    _csrf_token: Annotated[str, Header(alias=CSRF_HEADER)],
    response: Response,
    cookie_policy: FromDishka[BrowserCookiePolicy],
    module: FromDishka[IdentityFacade],
) -> Response:
    command = LogoutCommand()
    result = await module.execute(command)

    result.on_match(lambda _: None, raise_application_error)
    response.delete_cookie(
        SESSION_COOKIE,
        path="/api/v1",
        secure=cookie_policy.secure,
        httponly=True,
        samesite="lax",
    )
    response.status_code = 204
    return response


@router.post(
    "/auth/logout-all", tags=["identity"], responses=error_responses(400, 401, 403, 422, 503)
)
@inject
async def logout_all(
    _credentials: BrowserIdentity,
    _csrf_token: Annotated[str, Header(alias=CSRF_HEADER)],
    response: Response,
    cookie_policy: FromDishka[BrowserCookiePolicy],
    module: FromDishka[IdentityFacade],
) -> LogoutAllResponse:
    command = RevokeAllSessionsCommand()
    result = await module.execute(command)

    view = result.on_match(
        lambda value: LogoutAllResponse(revoked=value.revoked), raise_application_error
    )
    response.delete_cookie(
        SESSION_COOKIE,
        path="/api/v1",
        secure=cookie_policy.secure,
        httponly=True,
        samesite="lax",
    )
    return view
