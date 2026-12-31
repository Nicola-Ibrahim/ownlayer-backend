"""Private service-only API for Backend-approved delivery execution inputs."""

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Header, HTTPException, Response

from api.internal_hosting import _context_result
from api.internal_server_verification import WorkerContextSettings, _authenticate_worker
from hub.delivery_execution_contracts import DeliveryExecution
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


@router.post(
    "/internal/delivery/deployments/workflow-context",
    response_model=CustomerWorkflowDeploymentContext,
)
@inject
async def customer_workflow_deployment_context(
    request: CustomerWorkflowDeploymentContextRequest,
    execution: FromDishka[DeliveryExecution],
    response: Response,
    authorization: str | None = Header(default=None),
) -> CustomerWorkflowDeploymentContext:
    response.headers.update({"Cache-Control": "no-store", "Pragma": "no-cache"})
    if not WorkerContextSettings().delivery_execution_enabled:
        raise HTTPException(status_code=503, detail="Delivery execution is disabled")
    await _authenticate_worker(authorization)
    result = await execution.get_customer_workflow_deployment_context(request)
    return _context_result(result)


@router.post(
    "/internal/delivery/builds/context",
    response_model=ImageBuildExecutionContext,
)
@inject
async def image_build_execution_context(
    request: ImageBuildExecutionContextRequest,
    execution: FromDishka[DeliveryExecution],
    response: Response,
    authorization: str | None = Header(default=None),
) -> ImageBuildExecutionContext:
    response.headers.update({"Cache-Control": "no-store", "Pragma": "no-cache"})
    if not WorkerContextSettings().delivery_execution_enabled:
        raise HTTPException(status_code=503, detail="Delivery execution is disabled")
    await _authenticate_worker(authorization)
    result = await execution.get_image_build_execution_context(request)
    return _context_result(result)


@router.post(
    "/internal/delivery/deployments/runtime-context",
    response_model=DeploymentRuntimeContext,
)
@inject
async def deployment_runtime_context(
    request: DeploymentRuntimeContextRequest,
    execution: FromDishka[DeliveryExecution],
    response: Response,
    authorization: str | None = Header(default=None),
) -> DeploymentRuntimeContext:
    response.headers.update({"Cache-Control": "no-store", "Pragma": "no-cache"})
    if not WorkerContextSettings().delivery_execution_enabled:
        raise HTTPException(status_code=503, detail="Delivery execution is disabled")
    await _authenticate_worker(authorization)
    result = await execution.get_deployment_runtime_context(request)
    return _context_result(result)


@router.post(
    "/internal/delivery/previews/schedule",
    response_model=PreviewDeploymentScheduleResult,
)
@inject
async def schedule_preview_deployment(
    request: PreviewDeploymentScheduleRequest,
    execution: FromDishka[DeliveryExecution],
    authorization: str | None = Header(default=None),
) -> PreviewDeploymentScheduleResult:
    if not WorkerContextSettings().delivery_execution_enabled:
        raise HTTPException(status_code=503, detail="Delivery execution is disabled")
    await _authenticate_worker(authorization)
    result = await execution.schedule_preview_deployment(request)
    return _context_result(result)
