"""Project-scoped GitHub connector, repository, and access routes."""

from datetime import UTC, datetime
from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Query, Request, Response, status
from fastapi.responses import JSONResponse

from api.core.dependencies import BrowserIdentity, Credentials
from api.core.errors import APIError, error_responses, raise_application_error
from api.core.pagination import (
    PageCursor,
    PageLimit,
    decode_cursor,
    encode_cursor,
    parse_cursor_timestamp,
)
from api.hub.source_control.connections.schemas import (
    SourceControlConnectionPage,
    SourceControlConnectionView,
)
from api.settings.config import APISettings, BrowserCookiePolicy
from hub.application.source_control.connections.authorization import (
    CompleteGitHubConnectionCommand,
    StartGitHubConnectionCommand,
)
from hub.application.source_control.connections.disconnect import DisconnectGitHubCommand
from hub.application.source_control.connections.queries import (
    ListSourceControlConnectionsQuery,
)
from hub.contracts import HubFacade

_GITHUB_PKCE_COOKIE = "ownlayer_github_pkce"
_GITHUB_CALLBACK_PATH = "/api/v1/source-control/github/complete"

router = APIRouter()
project_router = APIRouter(prefix="/projects/{project_id}")


@project_router.post(
    "/connectors/github/authorization",
    responses=error_responses(401, 403, 503),
)
@inject
async def start_github_connection(
    project_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    cookie_policy: FromDishka[BrowserCookiePolicy],
) -> Response:
    command = StartGitHubConnectionCommand(project_id=project_id, now=datetime.now(UTC))
    result = await module.execute(command)
    value = result.on_match(lambda item: item, raise_application_error)
    response = JSONResponse({"authorization_url": value.authorization_url})
    response.set_cookie(
        _GITHUB_PKCE_COOKIE,
        value.pkce_verifier.get_secret_value(),
        httponly=True,
        secure=cookie_policy.secure,
        samesite="lax",
        path=_GITHUB_CALLBACK_PATH,
        max_age=600,
    )
    return response


@router.get(
    "/source-control/github/complete",
    include_in_schema=True,
    responses=error_responses(401, 403, 404, 422, 503),
)
@inject
async def complete_github_connection(
    request: Request,
    response: Response,
    _identity: BrowserIdentity,
    module: FromDishka[HubFacade],
    api_settings: FromDishka[APISettings],
    cookie_policy: FromDishka[BrowserCookiePolicy],
    state: str,
    installation_id: int | None = Query(default=None, gt=0),
    code: str | None = None,
    error: str | None = None,
) -> Response:
    try:
        project_id = UUID(state.split(".", 1)[0])
    except (ValueError, IndexError):
        raise APIError(
            400, "github_state_invalid", "GitHub authorization state is invalid"
        ) from None
    verifier = request.cookies.get(_GITHUB_PKCE_COOKIE)
    command = CompleteGitHubConnectionCommand(
        project_id=project_id,
        state=state,
        installation_id=installation_id,
        code=code,
        verifier=verifier,
        rejected=error is not None,
        now=datetime.now(UTC),
    )
    result = await module.execute(command)
    value = result.on_match(lambda item: item, raise_application_error)
    if value.authorization_url is not None:
        return Response(status_code=303, headers={"Location": value.authorization_url})
    target = f"{api_settings.frontend_origin}/projects/{project_id}"
    if value.rejected:
        target = f"{target}?github=cancelled"
    response.status_code = 303
    response.headers["Location"] = target
    response.delete_cookie(
        _GITHUB_PKCE_COOKIE,
        path=_GITHUB_CALLBACK_PATH,
        secure=cookie_policy.secure,
        httponly=True,
        samesite="lax",
    )
    return response


@project_router.get(
    "/connectors",
    response_model=SourceControlConnectionPage,
    responses=error_responses(400, 401, 403, 422, 503),
)
@inject
async def list_connectors(
    project_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    limit: PageLimit = 50,
    cursor: PageCursor = None,
) -> SourceControlConnectionPage:
    after = decode_cursor(cursor, parse_cursor_timestamp, UUID)
    query = ListSourceControlConnectionsQuery(
        project_id=project_id,
        after=(after[0], after[1]) if after else None,
        limit=limit,
    )
    result = await module.query(query)
    return result.on_match(
        lambda result: SourceControlConnectionPage(
            items=[
                SourceControlConnectionView.model_validate(value.model_dump())
                for value in result.items
            ],
            next_cursor=(
                encode_cursor(result.items[-1].connected_at.isoformat(), str(result.items[-1].id))
                if result.has_more and result.items
                else None
            ),
        ),
        raise_application_error,
    )


@project_router.delete(
    "/connectors/{connector_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def disconnect_github(
    project_id: UUID,
    connector_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> Response:
    command = DisconnectGitHubCommand(project_id=project_id, connector_id=connector_id)
    result = await module.execute(command)
    result.on_match(lambda _: None, raise_application_error)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


router.include_router(project_router)
