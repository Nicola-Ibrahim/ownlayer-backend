"""Project membership administration endpoints."""

from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Response

from api.core.dependencies import ProjectCredentials
from api.core.errors import error_responses, raise_application_error
from api.hub.projects.schemas import MembershipBody, ProjectMemberView
from hub.application.projects.list_project_members import ListProjectMembersQuery
from hub.application.projects.manage_project_membership import (
    ManageProjectMembershipCommand,
)
from hub.contracts import HubFacade

router = APIRouter(prefix="/projects/{project_id}")


@router.get(
    "/members",
    response_model=list[ProjectMemberView],
    responses=error_responses(400, 401, 403, 404, 422, 503),
    tags=["identity"],
)
@inject
async def list_project_members(
    project_id: UUID,
    _credentials: ProjectCredentials,
    response: Response,
    module: FromDishka[HubFacade],
) -> list[ProjectMemberView]:
    response.headers["Cache-Control"] = "no-store"
    query = ListProjectMembersQuery(project_id=project_id)
    result = await module.query(query)
    members = result.on_match(lambda value: value.items, raise_application_error)
    return [
        ProjectMemberView(
            user_id=member.user_id,
            username=member.username,
            role=member.role,
            is_active=member.is_active,
        )
        for member in members
    ]


@router.put(
    "/members/{user_id}",
    status_code=204,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
    tags=["identity"],
)
@inject
async def set_project_member(
    project_id: UUID,
    user_id: UUID,
    body: MembershipBody,
    _credentials: ProjectCredentials,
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
    "/members/{user_id}",
    status_code=204,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
    tags=["identity"],
)
@inject
async def remove_project_member(
    project_id: UUID,
    user_id: UUID,
    _credentials: ProjectCredentials,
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
