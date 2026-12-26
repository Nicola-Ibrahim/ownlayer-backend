"""Project-scoped workflow and deployment routes backed by GitHub Actions."""

from typing import Annotated
from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Header, Query, Request, Response, status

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
    WorkflowActionAccepted,
    WorkflowDispatchRequest,
    WorkflowLogView,
    WorkflowPage,
    WorkflowRunPage,
    WorkflowRunView,
    WorkflowView,
)
from hub.application.delivery.workflows.execution import (
    CancelWorkflowCommand,
    RetryWorkflowCommand,
    TriggerWorkflowCommand,
)
from hub.application.delivery.workflows.queries import (
    GetWorkflowLogsQuery,
    GetWorkflowRunQuery,
    ListWorkflowRunsQuery,
    ListWorkflowsQuery,
)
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


@router.post(
    "/repositories/{repository_id}/workflows/{workflow_id}/dispatch",
    response_model=WorkflowActionAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **error_responses(401, 403, 404, 409, 422, 503),
        202: {"headers": {"Location": {"schema": {"type": "string"}}}},
    },
)
@inject
async def trigger_workflow(
    project_id: UUID,
    repository_id: UUID,
    workflow_id: str,
    body: WorkflowDispatchRequest,
    request: Request,
    response: Response,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    idempotency_key: Annotated[
        str,
        Header(
            alias="Idempotency-Key",
            min_length=1,
            max_length=128,
            pattern=r"^[A-Za-z0-9._:-]+$",
            description="Stable client-generated key reused when retrying the same request.",
        ),
    ],
) -> WorkflowActionAccepted:
    command = TriggerWorkflowCommand(
        project_id=project_id,
        repository_id=repository_id,
        workflow_id=workflow_id,
        branch=body.branch,
        inputs=body.inputs,
        idempotency_key=idempotency_key,
    )
    result = await module.execute(command)
    run = result.on_match(lambda value: value, raise_application_error)
    status_url = (
        _workflow_run_url(request, project_id, repository_id, run.run_id)
        if run.run_id is not None
        else _workflow_runs_url(request, project_id, repository_id)
    )
    response.headers["Location"] = status_url
    return WorkflowActionAccepted(
        repository_id=repository_id,
        run_id=run.run_id,
        status="pending",
        status_url=status_url,
        replayed=run.replayed,
    )


@router.post(
    "/repositories/{repository_id}/workflow-runs/{run_id}/retry",
    response_model=WorkflowActionAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **error_responses(401, 403, 404, 409, 422, 503),
        202: {"headers": {"Location": {"schema": {"type": "string"}}}},
    },
)
@inject
async def retry_workflow(
    project_id: UUID,
    repository_id: UUID,
    run_id: str,
    request: Request,
    response: Response,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    idempotency_key: Annotated[
        str,
        Header(
            alias="Idempotency-Key",
            min_length=1,
            max_length=128,
            pattern=r"^[A-Za-z0-9._:-]+$",
            description="Stable client-generated key reused when retrying the same request.",
        ),
    ],
) -> WorkflowActionAccepted:
    command = RetryWorkflowCommand(
        project_id=project_id,
        repository_id=repository_id,
        run_id=run_id,
        idempotency_key=idempotency_key,
    )
    result = await module.execute(command)
    run = result.on_match(lambda value: value, raise_application_error)
    status_url = (
        _workflow_run_url(request, project_id, repository_id, run.run_id)
        if run.run_id is not None
        else _workflow_runs_url(request, project_id, repository_id)
    )
    response.headers["Location"] = status_url
    return WorkflowActionAccepted(
        repository_id=repository_id,
        run_id=run.run_id,
        status="pending",
        status_url=status_url,
        replayed=run.replayed,
    )


@router.post(
    "/repositories/{repository_id}/workflow-runs/{run_id}/cancel",
    response_model=WorkflowActionAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **error_responses(401, 403, 404, 409, 422, 503),
        202: {"headers": {"Location": {"schema": {"type": "string"}}}},
    },
)
@inject
async def cancel_workflow(
    project_id: UUID,
    repository_id: UUID,
    run_id: str,
    request: Request,
    response: Response,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    idempotency_key: Annotated[
        str,
        Header(
            alias="Idempotency-Key",
            min_length=1,
            max_length=128,
            pattern=r"^[A-Za-z0-9._:-]+$",
            description="Stable client-generated key reused when retrying the same request.",
        ),
    ],
) -> WorkflowActionAccepted:
    command = CancelWorkflowCommand(
        project_id=project_id,
        repository_id=repository_id,
        run_id=run_id,
        idempotency_key=idempotency_key,
    )
    result = await module.execute(command)
    run = result.on_match(lambda value: value, raise_application_error)
    status_url = (
        _workflow_run_url(request, project_id, repository_id, run.run_id)
        if run.run_id is not None
        else _workflow_runs_url(request, project_id, repository_id)
    )
    response.headers["Location"] = status_url
    return WorkflowActionAccepted(
        repository_id=repository_id,
        run_id=run.run_id,
        status="pending",
        status_url=status_url,
        replayed=run.replayed,
    )


def _workflow_run_url(request: Request, project_id: UUID, repository_id: UUID, run_id: str) -> str:
    return str(
        request.app.url_path_for(
            "get_workflow_run",
            project_id=project_id,
            repository_id=repository_id,
            run_id=run_id,
        )
    )


def _workflow_runs_url(request: Request, project_id: UUID, repository_id: UUID) -> str:
    return str(
        request.app.url_path_for(
            "list_workflow_runs",
            project_id=project_id,
            repository_id=repository_id,
        )
    )
