"""Project-scoped GitHub connector, repository, and access routes."""

from typing import Annotated, Literal
from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Query, Response, status

from api.core.dependencies import ProjectCredentials
from api.core.errors import error_responses, raise_application_error
from api.hub.source_control.schemas import (
    AvailableRepositoryView,
    BranchView,
    ConnectRepositoryRequest,
    CreatePrivateRepositoryRequest,
    PullRequestView,
    RepositoryAccessRequest,
    RepositoryMemberView,
    RepositoryView,
    SourceRevisionView,
)
from hub.application.source_control.repositories.access import (
    GrantRepositoryAccessCommand,
    RevokeRepositoryAccessCommand,
)
from hub.application.source_control.repositories.connect import ConnectRepositoryCommand
from hub.application.source_control.repositories.create import CreatePrivateRepositoryCommand
from hub.application.source_control.repositories.disconnect import DisconnectRepositoryCommand
from hub.application.source_control.repositories.pull_requests import (
    GetPullRequestQuery,
    ListPullRequestsQuery,
)
from hub.application.source_control.repositories.queries import (
    GetRepositoryQuery,
    ListAvailableRepositoriesQuery,
    ListBranchesQuery,
    ListRepositoriesQuery,
    ListRepositoryMembersQuery,
)
from hub.application.source_control.source.resolve_revision import ResolveSourceRevisionQuery
from hub.contracts import HubFacade

_GITHUB_PKCE_COOKIE = "ownlayer_github_pkce"
_GITHUB_CALLBACK_PATH = "/api/v1/source-control/github/complete"

router = APIRouter()


@router.get(
    "/projects/{project_id}/connectors/{connector_id}/repositories/available",
    operation_id="list_available_repositories",
    response_model=list[AvailableRepositoryView],
)
@inject
async def list_available_repositories(
    project_id: UUID,
    connector_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> list[AvailableRepositoryView]:
    query = ListAvailableRepositoriesQuery(project_id=project_id, connector_id=connector_id)
    result = await module.query(query)
    return result.on_match(
        lambda result: [
            AvailableRepositoryView.model_validate(value.model_dump()) for value in result.items
        ],
        raise_application_error,
    )


@router.post(
    "/projects/{project_id}/repositories",
    response_model=RepositoryView,
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(401, 403, 404, 409, 422, 503),
)
@inject
async def connect_repository(
    project_id: UUID,
    body: ConnectRepositoryRequest,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> RepositoryView:
    command = ConnectRepositoryCommand(
        project_id=project_id,
        connector_id=body.connector_id,
        provider_repository_id=body.provider_repository_id,
    )
    result = await module.execute(command)
    return result.on_match(
        lambda value: RepositoryView.model_validate(value.model_dump()), raise_application_error
    )


@router.post(
    "/projects/{project_id}/repositories/create-private",
    response_model=RepositoryView,
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(401, 403, 404, 409, 422, 503),
)
@inject
async def create_private_repository(
    project_id: UUID,
    body: CreatePrivateRepositoryRequest,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> RepositoryView:
    command = CreatePrivateRepositoryCommand(
        project_id=project_id,
        connector_id=body.connector_id,
        name=body.name,
        description=body.description,
    )
    result = await module.execute(command)
    return result.on_match(
        lambda value: RepositoryView.model_validate(
            {
                **value.model_dump(),
                "provider": "github",
            }
        ),
        raise_application_error,
    )


@router.get(
    "/projects/{project_id}/repositories/{repository_id}/branches",
    response_model=list[BranchView],
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def list_branches(
    project_id: UUID,
    repository_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> list[BranchView]:
    query = ListBranchesQuery(project_id=project_id, repository_id=repository_id)
    result = await module.query(query)
    return result.on_match(
        lambda value: [BranchView.model_validate(item.model_dump()) for item in value.items],
        raise_application_error,
    )


@router.get(
    "/projects/{project_id}/repositories/{repository_id}/source-revisions/resolve",
    response_model=SourceRevisionView,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def resolve_source_revision(
    project_id: UUID,
    repository_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
    ref: Annotated[str, Query(min_length=1, max_length=255)],
) -> SourceRevisionView:
    query = ResolveSourceRevisionQuery(project_id=project_id, repository_id=repository_id, ref=ref)
    result = await module.query(query)
    return result.on_match(
        lambda value: SourceRevisionView.model_validate(value.model_dump()), raise_application_error
    )


@router.get(
    "/projects/{project_id}/repositories/{repository_id}/pull-requests",
    response_model=list[PullRequestView],
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def list_pull_requests(
    project_id: UUID,
    repository_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
    state: Literal["open", "closed", "all"] = "open",
) -> list[PullRequestView]:
    query = ListPullRequestsQuery(project_id=project_id, repository_id=repository_id, state=state)
    result = await module.query(query)
    return result.on_match(
        lambda value: [PullRequestView.model_validate(item.model_dump()) for item in value.items],
        raise_application_error,
    )


@router.get(
    "/projects/{project_id}/repositories/{repository_id}/pull-requests/{pull_request_number}",
    response_model=PullRequestView,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def get_pull_request(
    project_id: UUID,
    repository_id: UUID,
    pull_request_number: int,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> PullRequestView:
    query = GetPullRequestQuery(
        project_id=project_id,
        repository_id=repository_id,
        pull_request_number=pull_request_number,
    )
    result = await module.query(query)
    return result.on_match(
        lambda value: PullRequestView.model_validate(value.model_dump()),
        raise_application_error,
    )


@router.get("/projects/{project_id}/repositories", response_model=list[RepositoryView])
@inject
async def list_repositories(
    project_id: UUID, _credentials: ProjectCredentials, module: FromDishka[HubFacade]
) -> list[RepositoryView]:
    query = ListRepositoriesQuery(project_id=project_id)
    result = await module.query(query)
    return result.on_match(
        lambda result: [
            RepositoryView.model_validate(value.model_dump()) for value in result.items
        ],
        raise_application_error,
    )


@router.get("/projects/{project_id}/repositories/{repository_id}", response_model=RepositoryView)
@inject
async def get_repository(
    project_id: UUID,
    repository_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> RepositoryView:
    query = GetRepositoryQuery(project_id=project_id, repository_id=repository_id)
    result = await module.query(query)
    return result.on_match(
        lambda value: RepositoryView.model_validate(value.model_dump()), raise_application_error
    )


@router.delete(
    "/projects/{project_id}/repositories/{repository_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def disconnect_repository(
    project_id: UUID,
    repository_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> Response:
    command = DisconnectRepositoryCommand(project_id=project_id, repository_id=repository_id)
    result = await module.execute(command)
    result.on_match(lambda _: None, raise_application_error)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put(
    "/projects/{project_id}/repositories/{repository_id}/members/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_responses(401, 403, 404, 409, 422, 503),
)
@inject
async def grant_repository_access(
    project_id: UUID,
    repository_id: UUID,
    user_id: UUID,
    body: RepositoryAccessRequest,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> Response:
    command = GrantRepositoryAccessCommand(
        project_id=project_id,
        repository_id=repository_id,
        user_id=user_id,
        role=body.role,
    )
    result = await module.execute(command)
    result.on_match(lambda _: None, raise_application_error)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete(
    "/projects/{project_id}/repositories/{repository_id}/members/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def revoke_repository_access(
    project_id: UUID,
    repository_id: UUID,
    user_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> Response:
    command = RevokeRepositoryAccessCommand(
        project_id=project_id,
        repository_id=repository_id,
        user_id=user_id,
    )
    result = await module.execute(command)
    result.on_match(lambda _: None, raise_application_error)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/projects/{project_id}/repositories/{repository_id}/members",
    response_model=list[RepositoryMemberView],
)
@inject
async def list_repository_members(
    project_id: UUID,
    repository_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> list[RepositoryMemberView]:
    query = ListRepositoryMembersQuery(project_id=project_id, repository_id=repository_id)
    result = await module.query(query)
    return result.on_match(
        lambda result: [
            RepositoryMemberView.model_validate(value.model_dump()) for value in result.items
        ],
        raise_application_error,
    )
