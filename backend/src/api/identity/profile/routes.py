"""Browser-only self-service profile routes."""

from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Header, Response

from api.core.dependencies import BrowserIdentity
from api.core.errors import error_responses, raise_application_error
from api.identity.authentication.credentials import (
    CSRF_HEADER,
)
from api.identity.profile.schemas import (
    ProfileResponse,
    UpdateProfileRequest,
)
from identity.application.profile.get_profile import GetProfileQuery
from identity.application.profile.update_profile import UpdateProfileCommand
from identity.infra.facade import IdentityFacade

router = APIRouter()


@router.get(
    "/me/profile",
    response_model=ProfileResponse,
    tags=["identity"],
    responses=error_responses(400, 401, 403, 503),
)
@inject
async def get_profile(
    _credentials: BrowserIdentity,
    response: Response,
    module: FromDishka[IdentityFacade],
) -> ProfileResponse:
    response.headers["Cache-Control"] = "no-store"
    query = GetProfileQuery()
    result = await module.query(query)

    return result.on_match(
        lambda profile: ProfileResponse(
            user_id=profile.user_id, username=profile.username, display_name=profile.display_name
        ),
        raise_application_error,
    )


@router.patch(
    "/me/profile",
    operation_id="update_profile",
    response_model=ProfileResponse,
    tags=["identity"],
    responses=error_responses(400, 401, 403, 422, 503),
)
@inject
async def update_profile(
    body: UpdateProfileRequest,
    _credentials: BrowserIdentity,
    response: Response,
    _csrf_token: Annotated[str, Header(alias=CSRF_HEADER)],
    module: FromDishka[IdentityFacade],
) -> ProfileResponse:
    command = UpdateProfileCommand(
        display_name=body.display_name,
    )
    result = await module.execute(command)

    view = result.on_match(
        lambda profile: ProfileResponse(
            user_id=profile.user_id, username=profile.username, display_name=profile.display_name
        ),
        raise_application_error,
    )
    response.headers["Cache-Control"] = "no-store"
    return view
