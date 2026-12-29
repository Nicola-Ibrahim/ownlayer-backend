"""Project-scoped GitHub connector, repository, and access routes."""

from typing import Annotated, Literal
from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Query, Request, Response, status

from api.core.dependencies import Credentials
from api.core.errors import error_responses, raise_application_error
from api.core.pagination import (
    PageCursor,
    PageLimit,
    decode_cursor,
    encode_cursor,
    parse_cursor_offset,
)
from api.hub.source_control.repositories.schemas import (
    AvailableRepositoryPage,
    AvailableRepositoryView,
    BranchPage,
    BranchView,
    ConnectRepositoryRequest,
    CreatePrivateRepositoryRequest,
    PullRequestPage,
    PullRequestView,
    RepositoryAccessRequest,
    RepositoryMemberPage,
    RepositoryMemberView,
    RepositoryPage,
    RepositoryView,
    SourceRevisionView,
)
from hub.application.source_control.repositories.connect_repository import ConnectRepositoryCommand
from hub.application.source_control.repositories.disconnect_repository import (
    DisconnectRepositoryCommand,
)
from hub.application.source_control.repositories.get_pull_request import GetPullRequestQuery
from hub.application.source_control.repositories.get_repository import GetRepositoryQuery
from hub.application.source_control.repositories.grant_repository_access import (
    GrantRepositoryAccessCommand,
)
from hub.application.source_control.repositories.list_available_repositories import (
    ListAvailableRepositoriesQuery,
)
from hub.application.source_control.repositories.list_branches import ListBranchesQuery
from hub.application.source_control.repositories.list_pull_requests import ListPullRequestsQuery
from hub.application.source_control.repositories.list_repositories import ListRepositoriesQuery
from hub.application.source_control.repositories.list_repository_members import (
    ListRepositoryMembersQuery,
)
from hub.application.source_control.repositories.request_private_repository_creation import (
    CreatePrivateRepositoryResult,
    GetPrivateRepositoryCreationQuery,
    RequestPrivateRepositoryCreationCommand,
)
from hub.application.source_control.repositories.revoke_repository_access import (
    RevokeRepositoryAccessCommand,
)
from hub.application.source_control.source.resolve_source_revision import ResolveSourceRevisionQuery
from hub.contracts import HubFacade

_GITHUB_PKCE_COOKIE = "ownlayer_github_pkce"
_GITHUB_CALLBACK_PATH = "/api/v1/source-control/github/complete"

router = APIRouter(prefix="/projects/{project_id}")


@router.get(
    "/connectors/{connector_id}/repositories/available",
    operation_id="list_available_repositories",
    response_model=AvailableRepositoryPage,
    responses=error_responses(400, 401, 403, 404, 422, 503),
)
@inject
async def list_available_repositories(
    project_id: UUID,
    connector_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    limit: PageLimit = 50,
    cursor: PageCursor = None,
) -> AvailableRepositoryPage:
    after = decode_cursor(cursor, parse_cursor_offset)
    query = ListAvailableRepositoriesQuery(
        project_id=project_id,
        connector_id=connector_id,
        offset=after[0] if after else 0,
        limit=limit,
    )
    result = await module.query(query)
    return result.on_match(
        lambda result: AvailableRepositoryPage(
            items=[
                AvailableRepositoryView.model_validate(value.model_dump()) for value in result.items
            ],
            next_cursor=(
                encode_cursor(str(result.next_offset))
                if result.has_more and result.next_offset is not None
                else None
            ),
        ),
        raise_application_error,
    )


@router.post(
    "/repositories",
    response_model=RepositoryView,
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(401, 403, 404, 409, 422, 503),
)
@inject
async def connect_repository(
    project_id: UUID,
    body: ConnectRepositoryRequest,
    _credentials: Credentials,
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
    "/repositories/create-private",
    operation_id="create_private_repository",
    response_model=CreatePrivateRepositoryResult,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **error_responses(401, 403, 404, 409, 422, 503),
        202: {"headers": {"Location": {"schema": {"type": "string"}}}},
    },
)
@inject
async def create_private_repository(
    project_id: UUID,
    body: CreatePrivateRepositoryRequest,
    request: Request,
    response: Response,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> CreatePrivateRepositoryResult:
    command = RequestPrivateRepositoryCreationCommand(
        project_id=project_id,
        connector_id=body.connector_id,
        name=body.name,
        description=body.description,
    )
    result = await module.execute(command)
    accepted = result.on_match(lambda value: value, raise_application_error)
    response.headers["Location"] = str(
        request.url_for(
            "get_private_repository_creation",
            project_id=str(project_id),
            creation_id=str(accepted.creation_id),
        )
    )
    return accepted


@router.get(
    "/repository-creations/{creation_id}",
    operation_id="get_private_repository_creation",
    response_model=CreatePrivateRepositoryResult,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def get_private_repository_creation(
    project_id: UUID,
    creation_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> CreatePrivateRepositoryResult:
    result = await module.query(
        GetPrivateRepositoryCreationQuery(project_id=project_id, creation_id=creation_id)
    )
    return result.on_match(lambda value: value, raise_application_error)


@router.get(
    "/repositories/{repository_id}/branches",
    response_model=BranchPage,
    responses=error_responses(400, 401, 403, 404, 422, 503),
)
@inject
async def list_branches(
    project_id: UUID,
    repository_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    limit: PageLimit = 50,
    cursor: PageCursor = None,
) -> BranchPage:
    after = decode_cursor(cursor, parse_cursor_offset)
    query = ListBranchesQuery(
        project_id=project_id,
        repository_id=repository_id,
        offset=after[0] if after else 0,
        limit=limit,
    )
    result = await module.query(query)
    return result.on_match(
        lambda value: BranchPage(
            items=[BranchView.model_validate(item.model_dump()) for item in value.items],
            next_cursor=(
                encode_cursor(str(query.offset + len(value.items))) if value.has_more else None
            ),
        ),
        raise_application_error,
    )


@router.get(
    "/repositories/{repository_id}/source-revisions/resolve",
    response_model=SourceRevisionView,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def resolve_source_revision(
    project_id: UUID,
    repository_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    ref: Annotated[str, Query(min_length=1, max_length=255)],
) -> SourceRevisionView:
    query = ResolveSourceRevisionQuery(project_id=project_id, repository_id=repository_id, ref=ref)
    result = await module.query(query)
    return result.on_match(
        lambda value: SourceRevisionView.model_validate(value.model_dump()), raise_application_error
    )


@router.get(
    "/repositories/{repository_id}/pull-requests",
    response_model=PullRequestPage,
    responses=error_responses(400, 401, 403, 404, 422, 503),
)
@inject
async def list_pull_requests(
    project_id: UUID,
    repository_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    state: Literal["open", "closed", "all"] = "open",
    limit: PageLimit = 50,
    cursor: PageCursor = None,
) -> PullRequestPage:
    after = decode_cursor(cursor, parse_cursor_offset)
    query = ListPullRequestsQuery(
        project_id=project_id,
        repository_id=repository_id,
        state=state,
        offset=after[0] if after else 0,
        limit=limit,
    )
    result = await module.query(query)
    return result.on_match(
        lambda value: PullRequestPage(
            items=[PullRequestView.model_validate(item.model_dump()) for item in value.items],
            next_cursor=(
                encode_cursor(str(query.offset + len(value.items))) if value.has_more else None
            ),
        ),
        raise_application_error,
    )


@router.get(
    "/repositories/{repository_id}/pull-requests/{pull_request_number}",
    response_model=PullRequestView,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def get_pull_request(
    project_id: UUID,
    repository_id: UUID,
    pull_request_number: int,
    _credentials: Credentials,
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


@router.get(
    "/repositories",
    response_model=RepositoryPage,
    responses=error_responses(400, 401, 403, 404, 422, 503),
)
@inject
async def list_repositories(
    project_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    limit: PageLimit = 50,
    cursor: PageCursor = None,
) -> RepositoryPage:
    after = decode_cursor(cursor, UUID)
    query = ListRepositoriesQuery(
        project_id=project_id,
        after=after[0] if after else None,
        limit=limit,
    )
    result = await module.query(query)
    return result.on_match(
        lambda result: RepositoryPage(
            items=[RepositoryView.model_validate(value.model_dump()) for value in result.items],
            next_cursor=(
                encode_cursor(str(result.items[-1].id))
                if result.has_more and result.items
                else None
            ),
        ),
        raise_application_error,
    )


@router.get("/repositories/{repository_id}", response_model=RepositoryView)
@inject
async def get_repository(
    project_id: UUID,
    repository_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> RepositoryView:
    query = GetRepositoryQuery(project_id=project_id, repository_id=repository_id)
    result = await module.query(query)
    return result.on_match(
        lambda value: RepositoryView.model_validate(value.model_dump()), raise_application_error
    )


@router.delete(
    "/repositories/{repository_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def disconnect_repository(
    project_id: UUID,
    repository_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> Response:
    command = DisconnectRepositoryCommand(project_id=project_id, repository_id=repository_id)
    result = await module.execute(command)
    result.on_match(lambda _: None, raise_application_error)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put(
    "/repositories/{repository_id}/members/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_responses(401, 403, 404, 409, 422, 503),
)
@inject
async def grant_repository_access(
    project_id: UUID,
    repository_id: UUID,
    user_id: UUID,
    body: RepositoryAccessRequest,
    _credentials: Credentials,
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
    "/repositories/{repository_id}/members/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def revoke_repository_access(
    project_id: UUID,
    repository_id: UUID,
    user_id: UUID,
    _credentials: Credentials,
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
    "/repositories/{repository_id}/members",
    response_model=RepositoryMemberPage,
    responses=error_responses(400, 401, 403, 404, 422, 503),
)
@inject
async def list_repository_members(
    project_id: UUID,
    repository_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    limit: PageLimit = 50,
    cursor: PageCursor = None,
) -> RepositoryMemberPage:
    after = decode_cursor(cursor, UUID)
    query = ListRepositoryMembersQuery(
        project_id=project_id,
        repository_id=repository_id,
        after=after[0] if after else None,
        limit=limit,
    )
    result = await module.query(query)
    return result.on_match(
        lambda result: RepositoryMemberPage(
            items=[
                RepositoryMemberView.model_validate(value.model_dump()) for value in result.items
            ],
            next_cursor=(
                encode_cursor(str(result.items[-1].user_id))
                if result.has_more and result.items
                else None
            ),
        ),
        raise_application_error,
    )
