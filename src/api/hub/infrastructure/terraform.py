"""Organization-scoped customer VPS onboarding endpoints."""

from typing import Literal
from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Request, Response
from fastapi.responses import StreamingResponse
from fastapi.sse import EventSourceResponse
from pydantic import BaseModel, ConfigDict, Field

from api.core.dependencies import Credentials
from api.core.errors import error_responses, raise_application_error
from api.core.sse import LastEventId, progress_urls, stream_progress_snapshots
from hub.application.infrastructure.connect_aws import (
    AwsCustomerConnectionResult,
    ConnectAwsAccountCommand,
)
from hub.application.infrastructure.terraform.approve import (
    ApproveTerraformPlanCommand,
)
from hub.application.infrastructure.terraform.create import (
    CreateTerraformStackCommand,
    TerraformStackResult,
)
from hub.application.infrastructure.terraform.disconnect import (
    DisconnectTerraformStackCommand,
)
from hub.application.infrastructure.terraform.plan import (
    RequestTerraformPlanCommand,
    TerraformRunResult,
)
from hub.application.infrastructure.terraform.queries import (
    GetTerraformRunQuery,
    GetTerraformStackQuery,
    ListTerraformRunsQuery,
    ListTerraformRunsResult,
    ListTerraformStacksQuery,
    ListTerraformStacksResult,
)
from hub.contracts import HubFacade

router = APIRouter(tags=["customer Terraform infrastructure"])


class ConnectAwsAccountBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    role_arn: str = Field(min_length=1, max_length=640)
    external_id: str = Field(min_length=16, max_length=128, repr=False)
    region: str = Field(min_length=1, max_length=40)
    state_bucket: str = Field(min_length=3, max_length=63)
    state_key_prefix: str = Field(min_length=1, max_length=500)


class CreateTerraformStackBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    connection_id: UUID
    name: str = Field(min_length=2, max_length=40)
    ssh_public_key: str = Field(min_length=32, max_length=16_384, repr=False)
    management_cidr: str = Field(min_length=9, max_length=18)
    network_cidr: str = Field(default="10.240.0.0/16", min_length=10, max_length=18)
    instance_type: str = Field(default="t3.medium", min_length=3, max_length=40)
    database_storage_gib: int = Field(default=100, ge=20, le=1000)


class ApproveTerraformPlanBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    plan_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    acknowledge_customer_cloud_costs: Literal[True]


class TerraformRunAcceptedView(TerraformRunResult):
    status_url: str
    events_url: str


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
    response_model=ListTerraformStacksResult,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def list_terraform_stacks(
    organization_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> ListTerraformStacksResult:
    result = await module.query(ListTerraformStacksQuery(organization_id=organization_id))
    return result.on_match(lambda value: value, raise_application_error)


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
    response_model=ListTerraformRunsResult,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def list_terraform_runs(
    organization_id: UUID,
    stack_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> ListTerraformRunsResult:
    result = await module.query(
        ListTerraformRunsQuery(organization_id=organization_id, stack_id=stack_id)
    )
    return result.on_match(lambda value: value, raise_application_error)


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
