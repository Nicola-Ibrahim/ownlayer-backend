"""Project-scoped workflow and deployment routes backed by GitHub Actions."""

from typing import Annotated
from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Query, status

from api.core.dependencies import ProjectCredentials
from api.core.errors import error_responses, raise_application_error
from api.hub.delivery.schemas import (
    BuildAcceptedView,
    BuildActionView,
    BuildLogsView,
    BuildRequest,
    BuildView,
)
from hub.application.delivery.builds.cancel import CancelBuildCommand
from hub.application.delivery.builds.queries import (
    GetBuildLogsQuery,
    GetBuildQuery,
    ListBuildsQuery,
)
from hub.application.delivery.builds.request import RequestBuildCommand
from hub.application.delivery.builds.retry import RetryBuildCommand
from hub.contracts import HubFacade

router = APIRouter()


@router.get(
    "/projects/{project_id}/repositories/{repository_id}/builds",
    response_model=list[BuildView],
    responses=error_responses(401, 403, 404, 422, 503),
)
@inject
async def list_builds(
    project_id: UUID,
    repository_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[BuildView]:
    query = ListBuildsQuery(project_id=project_id, repository_id=repository_id, limit=limit)
    result = await module.query(query)
    return result.on_match(
        lambda value: [BuildView.model_validate(item.model_dump()) for item in value.items],
        raise_application_error,
    )


@router.get(
    "/projects/{project_id}/repositories/{repository_id}/builds/{build_id}",
    response_model=BuildView,
    responses=error_responses(401, 403, 404, 422, 503),
)
@inject
async def get_build(
    project_id: UUID,
    repository_id: UUID,
    build_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> BuildView:
    query = GetBuildQuery(
        project_id=project_id,
        repository_id=repository_id,
        build_id=build_id,
    )
    result = await module.query(query)
    return result.on_match(
        lambda value: BuildView.model_validate(value.model_dump()), raise_application_error
    )


@router.get(
    "/projects/{project_id}/repositories/{repository_id}/builds/{build_id}/logs",
    response_model=BuildLogsView,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def get_build_logs(
    project_id: UUID,
    repository_id: UUID,
    build_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> BuildLogsView:
    query = GetBuildLogsQuery(
        project_id=project_id,
        repository_id=repository_id,
        build_id=build_id,
    )
    result = await module.query(query)
    return result.on_match(
        lambda value: BuildLogsView.model_validate(value.model_dump()), raise_application_error
    )


@router.post(
    "/projects/{project_id}/repositories/{repository_id}/builds/{build_id}/cancel",
    response_model=BuildActionView,
    responses=error_responses(401, 403, 404, 409, 422, 503),
)
@inject
async def cancel_build(
    project_id: UUID,
    repository_id: UUID,
    build_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> BuildActionView:
    command = CancelBuildCommand(
        project_id=project_id,
        repository_id=repository_id,
        build_id=build_id,
    )
    result = await module.execute(command)
    return result.on_match(
        lambda value: BuildActionView.model_validate(value.model_dump()), raise_application_error
    )


@router.post(
    "/projects/{project_id}/repositories/{repository_id}/builds/{build_id}/retry",
    response_model=BuildActionView,
    responses=error_responses(401, 403, 404, 409, 422, 503),
)
@inject
async def retry_build(
    project_id: UUID,
    repository_id: UUID,
    build_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> BuildActionView:
    command = RetryBuildCommand(
        project_id=project_id,
        repository_id=repository_id,
        build_id=build_id,
    )
    result = await module.execute(command)
    return result.on_match(
        lambda value: BuildActionView.model_validate(value.model_dump()), raise_application_error
    )


@router.post(
    "/projects/{project_id}/repositories/{repository_id}/builds",
    response_model=BuildAcceptedView,
    status_code=status.HTTP_202_ACCEPTED,
    responses=error_responses(401, 403, 404, 422, 503),
)
@inject
async def request_build(
    project_id: UUID,
    repository_id: UUID,
    body: BuildRequest,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> BuildAcceptedView:
    command = RequestBuildCommand(
        project_id=project_id,
        repository_id=repository_id,
        service_id=body.service_id,
        source_commit_sha=body.source_commit_sha,
        dockerfile_path=body.dockerfile_path,
        build_context=body.build_context,
        architecture=body.architecture,
    )
    result = await module.execute(command)
    return result.on_match(
        lambda value: BuildAcceptedView.model_validate(value.model_dump()), raise_application_error
    )
