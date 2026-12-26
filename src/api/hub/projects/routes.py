"""Project metadata routes."""

from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Response

from api.core.dependencies import Credentials
from api.core.errors import error_responses, raise_application_error
from api.core.pagination import PageCursor, PageLimit, decode_cursor, encode_cursor
from api.hub.projects.schemas import (
    EnvironmentPolicyBody,
    EnvironmentPolicyView,
    EnvironmentView,
    MembershipBody,
    ProjectEnvironmentCreateBody,
    ProjectMemberPage,
    ProjectMemberView,
    ProjectPage,
    ProjectUpdateBody,
    ProjectView,
)
from hub.application.projects.create_environment import CreateProjectEnvironmentCommand
from hub.application.projects.get_project import GetProjectQuery
from hub.application.projects.get_project_summary import (
    GetProjectSummaryQuery,
    GetProjectSummaryResult,
)
from hub.application.projects.list_project_members import ListProjectMembersQuery
from hub.application.projects.list_projects import ListProjectsQuery
from hub.application.projects.manage_project_membership import ManageProjectMembershipCommand
from hub.application.projects.update_environment_policy import UpdateEnvironmentPolicyCommand
from hub.application.projects.update_project import UpdateProjectCommand
from hub.contracts import HubFacade

router = APIRouter()


@router.get(
    "/projects",
    operation_id="list_projects",
    response_model=ProjectPage,
    responses=error_responses(400, 401, 403, 503),
    tags=["projects"],
)
@inject
async def list_projects(
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    limit: PageLimit = 50,
    cursor: PageCursor = None,
) -> ProjectPage:
    after = decode_cursor(cursor, UUID)
    query = ListProjectsQuery(after=after[0] if after else None, limit=limit)
    result = await module.query(query)
    return result.on_match(
        lambda result: ProjectPage(
            items=[ProjectView.model_validate(row.model_dump()) for row in result.items],
            next_cursor=(
                encode_cursor(str(result.items[-1].project_id))
                if result.has_more and result.items
                else None
            ),
        ),
        raise_application_error,
    )


@router.get(
    "/projects/{project_id}/summary",
    operation_id="get_project_summary",
    response_model=GetProjectSummaryResult,
    responses=error_responses(400, 401, 403, 404, 503),
    tags=["projects"],
)
@inject
async def get_project_summary(
    project_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> GetProjectSummaryResult:
    query = GetProjectSummaryQuery(project_id=project_id)
    result = await module.query(query)
    return result.on_match(lambda value: value, raise_application_error)


@router.post(
    "/projects/{project_id}/environments",
    response_model=EnvironmentView,
    status_code=201,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
    tags=["projects"],
)
@inject
async def create_project_environment(
    project_id: UUID,
    body: ProjectEnvironmentCreateBody,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> EnvironmentView:
    command = CreateProjectEnvironmentCommand(
        project_id=project_id,
        name=body.name,
        lifetime=body.lifetime,
        maximum_lifetime_seconds=body.maximum_lifetime_seconds,
    )
    result = await module.execute(command)
    return result.on_match(
        lambda value: EnvironmentView(
            id=value.environment_id,
            name=value.name,
            lifetime=value.lifetime,
            maximum_lifetime_seconds=value.maximum_lifetime_seconds,
        ),
        raise_application_error,
    )


@router.put(
    "/projects/{project_id}/environments/{environment_id}/policy",
    response_model=EnvironmentPolicyView,
    responses=error_responses(400, 401, 403, 404, 422, 503),
    tags=["projects"],
)
@inject
async def update_environment_policy(
    project_id: UUID,
    environment_id: UUID,
    body: EnvironmentPolicyBody,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> EnvironmentPolicyView:
    command = UpdateEnvironmentPolicyCommand(
        project_id=project_id,
        environment_id=environment_id,
        lifetime=body.lifetime,
        maximum_lifetime_seconds=body.maximum_lifetime_seconds,
    )
    result = await module.execute(command)
    return result.on_match(
        lambda value: EnvironmentPolicyView.model_validate(value.model_dump()),
        raise_application_error,
    )


@router.put(
    "/projects/{project_id}",
    response_model=ProjectView,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
    tags=["projects"],
)
@inject
async def update_project(
    project_id: UUID,
    body: ProjectUpdateBody,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> ProjectView:
    command = UpdateProjectCommand(project_id=project_id, name=body.name)
    result = await module.execute(command)
    return result.on_match(
        lambda value: ProjectView.model_validate(value.model_dump()), raise_application_error
    )


@router.get(
    "/projects/{project_id}",
    operation_id="get_project",
    response_model=ProjectView,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
    tags=["projects"],
)
@inject
async def get_project(
    project_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> ProjectView:
    query = GetProjectQuery(project_id=project_id)
    result = await module.query(query)
    return result.on_match(
        lambda value: ProjectView.model_validate(value.model_dump()), raise_application_error
    )


@router.get(
    "/projects/{project_id}/members",
    response_model=ProjectMemberPage,
    responses=error_responses(400, 401, 403, 404, 422, 503),
    tags=["identity"],
)
@inject
async def list_project_members(
    project_id: UUID,
    _credentials: Credentials,
    response: Response,
    module: FromDishka[HubFacade],
    limit: PageLimit = 50,
    cursor: PageCursor = None,
) -> ProjectMemberPage:
    response.headers["Cache-Control"] = "no-store"
    after = decode_cursor(cursor, UUID)
    query = ListProjectMembersQuery(
        project_id=project_id,
        after=after[0] if after else None,
        limit=limit,
    )
    result = await module.query(query)
    return result.on_match(
        lambda value: ProjectMemberPage(
            items=[
                ProjectMemberView(
                    user_id=member.user_id,
                    username=member.username,
                    role=member.role,
                    is_active=member.is_active,
                )
                for member in value.items
            ],
            next_cursor=(
                encode_cursor(str(value.items[-1].user_id))
                if value.has_more and value.items
                else None
            ),
        ),
        raise_application_error,
    )


@router.put(
    "/projects/{project_id}/members/{user_id}",
    status_code=204,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
    tags=["identity"],
)
@inject
async def set_project_member(
    project_id: UUID,
    user_id: UUID,
    body: MembershipBody,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> Response:
    command = ManageProjectMembershipCommand(
        project_id=project_id,
        user_id=user_id,
        role=body.role,
    )
    result = await module.execute(command)
    result.on_match(lambda value: value, raise_application_error)
    return Response(status_code=204)


@router.delete(
    "/projects/{project_id}/members/{user_id}",
    status_code=204,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
    tags=["identity"],
)
@inject
async def remove_project_member(
    project_id: UUID,
    user_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> Response:
    command = ManageProjectMembershipCommand(
        project_id=project_id,
        user_id=user_id,
        role=None,
    )
    result = await module.execute(command)
    result.on_match(lambda value: value, raise_application_error)
    return Response(status_code=204)
