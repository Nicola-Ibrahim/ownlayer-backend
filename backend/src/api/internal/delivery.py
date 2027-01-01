"""Private Worker context endpoints for application delivery execution."""

from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Depends

from api.internal.auth import worker_authentication
from api.internal.responses import context_result
from hub.application.delivery.deployments.get_customer_workflow_context import (
    GetCustomerWorkflowDeploymentContextCommand,
)
from hub.application.delivery.deployments.get_runtime_context import (
    GetDeploymentRuntimeContextCommand,
)
from hub.application.delivery.deployments.schedule_ready_preview import ScheduleReadyPreviewCommand
from hub.application.delivery.image_builds.get_execution_context import (
    GetImageBuildExecutionContextCommand,
)
from hub.contracts import HubFacade
from ownlayer_contracts.delivery import (
    CustomerWorkflowDeploymentContext,
    CustomerWorkflowDeploymentContextRequest,
    DeploymentRuntimeContext,
    DeploymentRuntimeContextRequest,
    ImageBuildExecutionContext,
    ImageBuildExecutionContextRequest,
    PreviewDeploymentScheduleRequest,
    PreviewDeploymentScheduleResult,
)

router = APIRouter()
_worker = worker_authentication("delivery_execution_enabled", "Delivery execution is disabled")


@router.post(
    "/internal/delivery/deployments/workflow-context",
    response_model=CustomerWorkflowDeploymentContext,
)
@inject
async def customer_workflow_deployment_context(
    request: CustomerWorkflowDeploymentContextRequest,
    facade: FromDishka[HubFacade],
    _authorized_worker: Annotated[None, Depends(_worker)],
) -> CustomerWorkflowDeploymentContext:
    command = GetCustomerWorkflowDeploymentContextCommand(request=request)
    return context_result(await facade.execute_internal(command))


@router.post("/internal/delivery/builds/context", response_model=ImageBuildExecutionContext)
@inject
async def image_build_execution_context(
    request: ImageBuildExecutionContextRequest,
    facade: FromDishka[HubFacade],
    _authorized_worker: Annotated[None, Depends(_worker)],
) -> ImageBuildExecutionContext:
    command = GetImageBuildExecutionContextCommand(request=request)
    return context_result(await facade.execute_internal(command))


@router.post(
    "/internal/delivery/deployments/runtime-context",
    response_model=DeploymentRuntimeContext,
)
@inject
async def deployment_runtime_context(
    request: DeploymentRuntimeContextRequest,
    facade: FromDishka[HubFacade],
    _authorized_worker: Annotated[None, Depends(_worker)],
) -> DeploymentRuntimeContext:
    command = GetDeploymentRuntimeContextCommand(request=request)
    return context_result(await facade.execute_internal(command))


@router.post(
    "/internal/delivery/previews/schedule",
    response_model=PreviewDeploymentScheduleResult,
)
@inject
async def schedule_preview_deployment(
    request: PreviewDeploymentScheduleRequest,
    facade: FromDishka[HubFacade],
    _authorized_worker: Annotated[None, Depends(_worker)],
) -> PreviewDeploymentScheduleResult:
    command = ScheduleReadyPreviewCommand(request=request)
    return context_result(await facade.execute_internal(command))
