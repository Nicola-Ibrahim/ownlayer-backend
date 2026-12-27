"""Project-scoped workflow and deployment routes backed by GitHub Actions."""

from typing import Annotated
from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Query

from api.core.dependencies import Credentials
from api.core.errors import error_responses, raise_application_error
from api.core.pagination import (
    PageCursor,
    PageLimit,
    decode_cursor,
    encode_cursor,
    parse_cursor_offset,
)
from api.hub.delivery.workflows.schemas import (
    WorkflowLogView,
    WorkflowPage,
    WorkflowRunPage,
    WorkflowRunView,
    WorkflowView,
)
from hub.application.delivery.workflows.get_workflow_logs import GetWorkflowLogsQuery
from hub.application.delivery.workflows.get_workflow_run import GetWorkflowRunQuery
from hub.application.delivery.workflows.list_workflow_runs import ListWorkflowRunsQuery
from hub.application.delivery.workflows.list_workflows import ListWorkflowsQuery
from hub.contracts import HubFacade

router = APIRouter()


@router.get(
    "/repositories/{repository_id}/workflows",
    response_model=WorkflowPage,
    responses=error_responses(400, 401, 403, 404, 422, 503),
)
@inject
async def list_workflows(
    project_id: UUID,
    repository_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    limit: PageLimit = 50,
    cursor: PageCursor = None,
) -> WorkflowPage:
    after = decode_cursor(cursor, parse_cursor_offset)
    query = ListWorkflowsQuery(
        project_id=project_id,
        repository_id=repository_id,
        offset=after[0] if after else 0,
        limit=limit,
    )
    result = await module.query(query)
    return result.on_match(
        lambda result: WorkflowPage(
            items=[WorkflowView.model_validate(value.model_dump()) for value in result.items],
            next_cursor=(
                encode_cursor(str(query.offset + len(result.items))) if result.has_more else None
            ),
        ),
        raise_application_error,
    )


@router.get(
    "/repositories/{repository_id}/workflow-runs",
    response_model=WorkflowRunPage,
    responses=error_responses(400, 401, 403, 404, 422, 503),
)
@inject
async def list_workflow_runs(
    project_id: UUID,
    repository_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    workflow_id: Annotated[str | None, Query(max_length=20, pattern=r"^[0-9]+$")] = None,
    limit: PageLimit = 50,
    cursor: PageCursor = None,
) -> WorkflowRunPage:
    after = decode_cursor(cursor, parse_cursor_offset)
    query = ListWorkflowRunsQuery(
        project_id=project_id,
        repository_id=repository_id,
        workflow_id=workflow_id,
        offset=after[0] if after else 0,
        limit=limit,
    )
    result = await module.query(query)
    return result.on_match(
        lambda result: WorkflowRunPage(
            items=[WorkflowRunView.model_validate(value.model_dump()) for value in result.items],
            next_cursor=(
                encode_cursor(str(query.offset + len(result.items))) if result.has_more else None
            ),
        ),
        raise_application_error,
    )


@router.get(
    "/repositories/{repository_id}/workflow-runs/{run_id}",
    response_model=WorkflowRunView,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def get_workflow_run(
    project_id: UUID,
    repository_id: UUID,
    run_id: str,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> WorkflowRunView:
    query = GetWorkflowRunQuery(
        project_id=project_id,
        repository_id=repository_id,
        run_id=run_id,
    )
    result = await module.query(query)
    return result.on_match(
        lambda value: WorkflowRunView.model_validate(value.model_dump()), raise_application_error
    )


@router.get(
    "/repositories/{repository_id}/workflow-runs/{run_id}/logs",
    response_model=list[WorkflowLogView],
    responses=error_responses(401, 403, 404, 413, 503),
)
@inject
async def get_workflow_logs(
    project_id: UUID,
    repository_id: UUID,
    run_id: str,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> list[WorkflowLogView]:
    query = GetWorkflowLogsQuery(
        project_id=project_id,
        repository_id=repository_id,
        run_id=run_id,
    )
    result = await module.query(query)
    return result.on_match(
        lambda result: [
            WorkflowLogView(name=log.name, content=log.content) for log in result.items
        ],
        raise_application_error,
    )
