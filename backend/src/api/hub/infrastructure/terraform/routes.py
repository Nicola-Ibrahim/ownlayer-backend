"""Organization-scoped customer VPS onboarding endpoints."""

from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Request, Response
from fastapi.responses import StreamingResponse
from fastapi.sse import EventSourceResponse

from api.core.dependencies import Credentials
from api.core.errors import error_responses, raise_application_error
from api.core.pagination import (
    PageCursor,
    PageLimit,
    decode_cursor,
    encode_cursor,
    parse_cursor_timestamp,
)
from api.core.sse import LastEventId, progress_urls, stream_progress_snapshots
from api.hub.infrastructure.terraform.schemas import (
    ApproveTerraformPlanBody,
    ConnectAwsAccountBody,
    CreateTerraformStackBody,
    TerraformRunAcceptedView,
    TerraformRunPage,
    TerraformStackPage,
)
from hub.application.infrastructure.connect_aws_account import (
    AwsCustomerConnectionResult,
    ConnectAwsAccountCommand,
)
from hub.application.infrastructure.terraform.approve_terraform_plan import (
    ApproveTerraformPlanCommand,
)
from hub.application.infrastructure.terraform.create_terraform_stack import (
    CreateTerraformStackCommand,
    TerraformStackResult,
)
from hub.application.infrastructure.terraform.disconnect_terraform_stack import (
    DisconnectTerraformStackCommand,
)
from hub.application.infrastructure.terraform.get_terraform_run import GetTerraformRunQuery
from hub.application.infrastructure.terraform.get_terraform_stack import GetTerraformStackQuery
from hub.application.infrastructure.terraform.list_terraform_runs import ListTerraformRunsQuery
from hub.application.infrastructure.terraform.list_terraform_stacks import (
    ListTerraformStacksQuery,
)
from hub.application.infrastructure.terraform.request_terraform_plan import (
    RequestTerraformPlanCommand,
    TerraformRunResult,
)
from hub.infra.facade import HubFacade

router = APIRouter(tags=["customer Terraform infrastructure"])


@router.post(
    "/organizations/{organization_id}/aws-connections",
    response_model=AwsCustomerConnectionResult,
    status_code=201,
    responses=error_responses(401, 403, 409, 422, 503),
)
@inject
async def connect_aws_account(
    organization_id: UUID,
    body: ConnectAwsAccountBody,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> AwsCustomerConnectionResult:
    command = ConnectAwsAccountCommand(organization_id=organization_id, **body.model_dump())
    result = await module.execute(command)
    return result.on_match(lambda value: value, raise_application_error)


@router.post(
    "/organizations/{organization_id}/terraform-stacks",
    response_model=TerraformStackResult,
    status_code=201,
    responses=error_responses(401, 403, 404, 409, 422, 503),
)
@inject
async def create_terraform_stack(
    organization_id: UUID,
    body: CreateTerraformStackBody,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> TerraformStackResult:
    command = CreateTerraformStackCommand(
        organization_id=organization_id,
        **body.model_dump(),
    )
    result = await module.execute(command)
    return result.on_match(lambda value: value, raise_application_error)


@router.get(
    "/organizations/{organization_id}/terraform-stacks",
    response_model=TerraformStackPage,
    responses=error_responses(400, 401, 403, 404, 422, 503),
)
@inject
async def list_terraform_stacks(
    organization_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    limit: PageLimit = 50,
    cursor: PageCursor = None,
) -> TerraformStackPage:
    after = decode_cursor(cursor, parse_cursor_timestamp, UUID)
    query = ListTerraformStacksQuery(
        organization_id=organization_id,
        after=(after[0], after[1]) if after else None,
        limit=limit,
    )
    result = await module.query(query)
    return result.on_match(
        lambda value: TerraformStackPage(
            items=list(value.items),
            next_cursor=(
                encode_cursor(value.items[-1].created_at.isoformat(), str(value.items[-1].stack_id))
                if value.has_more and value.items
                else None
            ),
        ),
        raise_application_error,
    )


@router.get(
    "/organizations/{organization_id}/terraform-stacks/{stack_id}",
    response_model=TerraformStackResult,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def get_terraform_stack(
    organization_id: UUID,
    stack_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> TerraformStackResult:
    result = await module.query(
        GetTerraformStackQuery(organization_id=organization_id, stack_id=stack_id)
    )
    return result.on_match(lambda value: value, raise_application_error)


@router.delete(
    "/organizations/{organization_id}/terraform-stacks/{stack_id}",
    response_model=TerraformStackResult,
    responses=error_responses(401, 403, 404, 409, 422, 503),
)
@inject
async def disconnect_terraform_stack(
    organization_id: UUID,
    stack_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> TerraformStackResult:
    command = DisconnectTerraformStackCommand(
        organization_id=organization_id,
        stack_id=stack_id,
    )
    result = await module.execute(command)
    return result.on_match(lambda value: value, raise_application_error)


@router.post(
    "/organizations/{organization_id}/terraform-stacks/{stack_id}/plans",
    response_model=TerraformRunAcceptedView,
    status_code=202,
    responses={
        **error_responses(401, 403, 404, 409, 503),
        202: {"headers": {"Location": {"schema": {"type": "string"}}}},
    },
)
@inject
async def request_terraform_plan(
    organization_id: UUID,
    stack_id: UUID,
    request: Request,
    response: Response,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> TerraformRunAcceptedView:
    result = await module.execute(
        RequestTerraformPlanCommand(organization_id=organization_id, stack_id=stack_id)
    )
    run = result.on_match(lambda value: value, raise_application_error)
    status_url, events_url = progress_urls(
        request,
        status_route_name="get_terraform_run",
        events_route_name="stream_terraform_run_events",
        path_parameters={
            "organization_id": organization_id,
            "stack_id": stack_id,
            "run_id": run.run_id,
        },
    )
    response.headers["Location"] = status_url
    return TerraformRunAcceptedView(
        **run.model_dump(), status_url=status_url, events_url=events_url
    )


@router.get(
    "/organizations/{organization_id}/terraform-stacks/{stack_id}/runs",
    response_model=TerraformRunPage,
    responses=error_responses(400, 401, 403, 404, 422, 503),
)
@inject
async def list_terraform_runs(
    organization_id: UUID,
    stack_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    limit: PageLimit = 50,
    cursor: PageCursor = None,
) -> TerraformRunPage:
    after = decode_cursor(cursor, parse_cursor_timestamp, UUID)
    query = ListTerraformRunsQuery(
        organization_id=organization_id,
        stack_id=stack_id,
        after=(after[0], after[1]) if after else None,
        limit=limit,
    )
    result = await module.query(query)
    return result.on_match(
        lambda value: TerraformRunPage(
            items=list(value.items),
            next_cursor=(
                encode_cursor(value.items[-1].created_at.isoformat(), str(value.items[-1].run_id))
                if value.has_more and value.items
                else None
            ),
        ),
        raise_application_error,
    )


@router.get(
    "/organizations/{organization_id}/terraform-stacks/{stack_id}/runs/{run_id}",
    response_model=TerraformRunResult,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def get_terraform_run(
    organization_id: UUID,
    stack_id: UUID,
    run_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> TerraformRunResult:
    result = await module.query(
        GetTerraformRunQuery(
            organization_id=organization_id,
            stack_id=stack_id,
            run_id=run_id,
        )
    )
    return result.on_match(lambda value: value, raise_application_error)


@router.get(
    "/organizations/{organization_id}/terraform-stacks/{stack_id}/runs/{run_id}/events",
    operation_id="stream_terraform_run_events",
    response_class=StreamingResponse,
    response_model=None,
    responses={
        200: {
            "description": "Current feature-gated Terraform run status snapshots",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        },
        **error_responses(401, 403, 404, 422, 503),
    },
)
@inject
async def stream_terraform_run_events(
    organization_id: UUID,
    stack_id: UUID,
    run_id: UUID,
    request: Request,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    last_event_id: LastEventId = None,
) -> EventSourceResponse:
    query = GetTerraformRunQuery(
        organization_id=organization_id,
        stack_id=stack_id,
        run_id=run_id,
    )

    async def fetch_snapshot() -> TerraformRunResult:
        result = await module.query(query)
        return result.on_match(lambda item: item, raise_application_error)

    return await stream_progress_snapshots(
        request=request,
        fetch_snapshot=fetch_snapshot,
        terminal_statuses=frozenset({"planned", "succeeded", "failed", "stale"}),
        last_event_id=last_event_id,
        resource_name="terraform_run",
        timeout_seconds=30 * 60,
    )


@router.post(
    "/organizations/{organization_id}/terraform-stacks/{stack_id}/runs/{run_id}/approve",
    response_model=TerraformRunAcceptedView,
    status_code=202,
    responses={
        **error_responses(401, 403, 404, 409, 422, 503),
        202: {"headers": {"Location": {"schema": {"type": "string"}}}},
    },
)
@inject
async def approve_terraform_plan(
    organization_id: UUID,
    stack_id: UUID,
    run_id: UUID,
    body: ApproveTerraformPlanBody,
    request: Request,
    response: Response,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> TerraformRunAcceptedView:
    result = await module.execute(
        ApproveTerraformPlanCommand(
            organization_id=organization_id,
            stack_id=stack_id,
            run_id=run_id,
            plan_digest=body.plan_digest,
            acknowledge_customer_cloud_costs=body.acknowledge_customer_cloud_costs,
        )
    )
    run = result.on_match(lambda value: value, raise_application_error)
    status_url, events_url = progress_urls(
        request,
        status_route_name="get_terraform_run",
        events_route_name="stream_terraform_run_events",
        path_parameters={
            "organization_id": organization_id,
            "stack_id": stack_id,
            "run_id": run_id,
        },
    )
    response.headers["Location"] = status_url
    return TerraformRunAcceptedView(
        **run.model_dump(), status_url=status_url, events_url=events_url
    )
