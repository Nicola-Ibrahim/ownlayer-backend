"""Project-scoped workflow and deployment routes backed by GitHub Actions."""

from typing import Annotated
from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Query, status

from api.core.dependencies import ProjectCredentials
from api.core.errors import error_responses, raise_application_error
from api.hub.delivery.schemas import (
    WorkflowActionAccepted,
    WorkflowDispatchRequest,
    WorkflowLogView,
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
    "/projects/{project_id}/repositories/{repository_id}/workflows",
    response_model=list[WorkflowView],
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def list_workflows(
    project_id: UUID,
    repository_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> list[WorkflowView]:
    query = ListWorkflowsQuery(project_id=project_id, repository_id=repository_id)
    result = await module.query(query)
    return result.on_match(
        lambda result: [WorkflowView.model_validate(value.model_dump()) for value in result.items],
        raise_application_error,
    )


@router.get(
    "/projects/{project_id}/repositories/{repository_id}/workflow-runs",
    response_model=list[WorkflowRunView],
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def list_workflow_runs(
    project_id: UUID,
    repository_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
    workflow_id: Annotated[str | None, Query(max_length=20, pattern=r"^[0-9]+$")] = None,
) -> list[WorkflowRunView]:
    query = ListWorkflowRunsQuery(
        project_id=project_id,
        repository_id=repository_id,
        workflow_id=workflow_id,
    )
    result = await module.query(query)
    return result.on_match(
        lambda result: [
            WorkflowRunView.model_validate(value.model_dump()) for value in result.items
        ],
        raise_application_error,
    )


@router.get(
    "/projects/{project_id}/repositories/{repository_id}/workflow-runs/{run_id}",
    response_model=WorkflowRunView,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def get_workflow_run(
    project_id: UUID,
    repository_id: UUID,
    run_id: str,
    _credentials: ProjectCredentials,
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
    "/projects/{project_id}/repositories/{repository_id}/workflow-runs/{run_id}/logs",
    response_model=list[WorkflowLogView],
    responses=error_responses(401, 403, 404, 413, 503),
)
@inject
async def get_workflow_logs(
    project_id: UUID,
    repository_id: UUID,
    run_id: str,
    _credentials: ProjectCredentials,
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
    "/projects/{project_id}/repositories/{repository_id}/workflows/{workflow_id}/dispatch",
    response_model=WorkflowActionAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    responses=error_responses(401, 403, 404, 422, 503),
)
@inject
async def trigger_workflow(
    project_id: UUID,
    repository_id: UUID,
    workflow_id: str,
    body: WorkflowDispatchRequest,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> WorkflowActionAccepted:
    command = TriggerWorkflowCommand(
        project_id=project_id,
        repository_id=repository_id,
        workflow_id=workflow_id,
        branch=body.branch,
        inputs=body.inputs,
    )
    result = await module.execute(command)
    result.on_match(lambda _: None, raise_application_error)
    return WorkflowActionAccepted(repository_id=repository_id)


@router.post(
    "/projects/{project_id}/repositories/{repository_id}/workflow-runs/{run_id}/retry",
    response_model=WorkflowActionAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    responses=error_responses(401, 403, 404, 422, 503),
)
@inject
async def retry_workflow(
    project_id: UUID,
    repository_id: UUID,
    run_id: str,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> WorkflowActionAccepted:
    command = RetryWorkflowCommand(
        project_id=project_id,
        repository_id=repository_id,
        run_id=run_id,
    )
    result = await module.execute(command)
    result.on_match(lambda _: None, raise_application_error)
    return WorkflowActionAccepted(repository_id=repository_id)


@router.post(
    "/projects/{project_id}/repositories/{repository_id}/workflow-runs/{run_id}/cancel",
    response_model=WorkflowActionAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    responses=error_responses(401, 403, 404, 422, 503),
)
@inject
async def cancel_workflow(
    project_id: UUID,
    repository_id: UUID,
    run_id: str,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> WorkflowActionAccepted:
    command = CancelWorkflowCommand(
        project_id=project_id,
        repository_id=repository_id,
        run_id=run_id,
    )
    result = await module.execute(command)
    result.on_match(lambda _: None, raise_application_error)
    return WorkflowActionAccepted(repository_id=repository_id)
