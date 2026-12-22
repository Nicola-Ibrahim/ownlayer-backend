"""Project-scoped environment-instance monitoring endpoints."""

from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, status

from api.core.dependencies import ProjectCredentials
from api.core.errors import error_responses, raise_application_error
from api.core.pagination import (
    DEFAULT_PAGE_SIZE,
    PageLimit,
    decode_cursor,
    encode_cursor,
)
from api.hub.environments.schemas import (
    EnvironmentCleanupRequestedView,
    EnvironmentInstancePage,
    EnvironmentInstanceView,
    PreviewEnvironmentAcceptedView,
    PreviewEnvironmentRequest,
)
from hub.application.environments.delete_instance import DeleteEnvironmentInstanceCommand
from hub.application.environments.queries import (
    GetEnvironmentInstanceQuery,
    ListEnvironmentInstancesQuery,
)
from hub.application.environments.request_preview import RequestPreviewEnvironmentCommand
from hub.contracts import HubFacade

router = APIRouter()


@router.delete(
    "/projects/{project_id}/environment-instances/{instance_id}",
    response_model=EnvironmentCleanupRequestedView,
    responses=error_responses(401, 403, 404, 409, 422, 503),
    tags=["environments"],
)
@inject
async def delete_environment_instance(
    project_id: UUID,
    instance_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> EnvironmentCleanupRequestedView:
    result = await module.execute(
        DeleteEnvironmentInstanceCommand(project_id=project_id, instance_id=instance_id)
    )
    return result.on_match(
        lambda value: EnvironmentCleanupRequestedView.model_validate(value.model_dump()),
        raise_application_error,
    )


@router.post(
    "/projects/{project_id}/preview-environments",
    operation_id="request_preview_environment",
    response_model=PreviewEnvironmentAcceptedView,
    status_code=status.HTTP_202_ACCEPTED,
    responses=error_responses(401, 403, 404, 409, 422, 503),
    tags=["environments"],
)
@inject
async def request_preview_environment(
    project_id: UUID,
    request: PreviewEnvironmentRequest,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> PreviewEnvironmentAcceptedView:
    command = RequestPreviewEnvironmentCommand(
        project_id=project_id,
        repository_id=request.repository_id,
        **request.model_dump(),
    )
    result = await module.execute(command)
    return result.on_match(
        lambda value: PreviewEnvironmentAcceptedView.model_validate(value.model_dump()),
        raise_application_error,
    )


@router.get(
    "/projects/{project_id}/environment-instances",
    operation_id="list_environment_instances",
    response_model=EnvironmentInstancePage,
    responses=error_responses(400, 401, 403, 404, 422, 503),
    tags=["environments"],
)
@inject
async def list_environment_instances(
    project_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
    cursor: str | None = None,
    limit: PageLimit = DEFAULT_PAGE_SIZE,
    status: str | None = None,
) -> EnvironmentInstancePage:
    after = decode_cursor(cursor, UUID)
    query = ListEnvironmentInstancesQuery(
        project_id=project_id,
        after=after[0] if after else None,
        limit=limit,
        status=status,
    )
    result = await module.query(query)
    return result.on_match(
        lambda value: EnvironmentInstancePage(
            items=[
                EnvironmentInstanceView.model_validate(item.model_dump()) for item in value.items
            ],
            next_cursor=(
                encode_cursor(str(value.items[-1].id)) if value.has_more and value.items else None
            ),
        ),
        raise_application_error,
    )


@router.get(
    "/projects/{project_id}/environment-instances/{instance_id}",
    operation_id="get_environment_instance",
    response_model=EnvironmentInstanceView,
    responses=error_responses(401, 403, 404, 422, 503),
    tags=["environments"],
)
@inject
async def get_environment_instance(
    project_id: UUID,
    instance_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> EnvironmentInstanceView:
    result = await module.query(
        GetEnvironmentInstanceQuery(project_id=project_id, instance_id=instance_id)
    )
    return result.on_match(
        lambda value: EnvironmentInstanceView.model_validate(value.model_dump()),
        raise_application_error,
    )
