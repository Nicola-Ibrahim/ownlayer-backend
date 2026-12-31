"""Private Worker context endpoints for resource provider execution."""

import hmac
from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Header, HTTPException, Response

from api.internal_server_verification import WorkerContextSettings
from backend_core.authorization.contracts import AuthorizationDenied
from hub.application.resources.expire_resource_leases import ExpireResourceLeasesResult
from hub.application.resources.request_reconciliation import RequestResourceReconciliationResult
from hub.application.shared.errors import HubApplicationError
from hub.environment_execution_contracts import (
    EnvironmentCleanupRequested,
    EnvironmentExecution,
    ExpireEnvironmentInstancesResult,
)
from hub.resource_execution_contracts import ResourceExecution
from ownlayer_contracts.resources import (
    DatabaseRuntimeContext,
    DatabaseRuntimeContextRequest,
    ResourceExecutionContext,
    ResourceExecutionContextRequest,
    ResourceReconciliationRequest,
)

router = APIRouter()
_NO_STORE_HEADERS = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def _authorize_worker(authorization: str | None) -> None:
    settings = WorkerContextSettings()
    if not any(
        (
            settings.local_provider_enabled,
            settings.rds_provider_enabled,
            settings.ec2_vm_provider_enabled,
            settings.deployment_provider_enabled,
        )
    ):
        raise HTTPException(
            status_code=503, detail="Resource execution is disabled", headers=_NO_STORE_HEADERS
        )
    if settings.worker_execution_token is None:
        raise HTTPException(
            status_code=503,
            detail="Service authentication is unavailable",
            headers=_NO_STORE_HEADERS,
        )
    expected = f"Bearer {settings.worker_execution_token.get_secret_value()}"
    if authorization is None or not hmac.compare_digest(authorization, expected):
        raise HTTPException(
            status_code=401, detail="Service authentication failed", headers=_NO_STORE_HEADERS
        )


@router.post("/internal/resource-operations/context", response_model=ResourceExecutionContext)
@inject
async def resource_execution_context(
    request: ResourceExecutionContextRequest,
    execution: FromDishka[ResourceExecution],
    response: Response,
    authorization: str | None = Header(default=None),
) -> ResourceExecutionContext:
    response.headers.update(_NO_STORE_HEADERS)
    _authorize_worker(authorization)
    result = await execution.get_resource_execution_context(request)
    if result.is_fail:
        error = result.failure.error
        if isinstance(error, AuthorizationDenied):
            raise HTTPException(
                status_code=403,
                detail="Execution context is unavailable",
                headers=_NO_STORE_HEADERS,
            )
        if isinstance(error, HubApplicationError):
            status = {
                "not_found": 404,
                "conflict": 409,
                "invalid": 422,
                "forbidden": 403,
                "unavailable": 503,
                "upstream_failure": 503,
                "internal": 503,
                "response_too_large": 502,
            }[error.kind]
            raise HTTPException(status_code=status, detail=error.message, headers=_NO_STORE_HEADERS)
        raise HTTPException(
            status_code=503,
            detail="Resource execution context is temporarily unavailable",
            headers=_NO_STORE_HEADERS,
        )
    return result.value


@router.post("/internal/resource-leases/expire", response_model=ExpireResourceLeasesResult)
@inject
async def expire_resource_leases(
    execution: FromDishka[ResourceExecution],
    response: Response,
    authorization: str | None = Header(default=None),
) -> ExpireResourceLeasesResult:
    response.headers.update(_NO_STORE_HEADERS)
    _authorize_worker(authorization)
    result = await execution.expire_resource_leases()
    if result.is_fail:
        raise HTTPException(
            status_code=503,
            detail="Resource lease expiration is temporarily unavailable",
            headers=_NO_STORE_HEADERS,
        )
    return result.value


@router.post(
    "/internal/resource-operations/reconcile",
    response_model=RequestResourceReconciliationResult,
)
@inject
async def request_resource_reconciliation(
    request: ResourceReconciliationRequest,
    execution: FromDishka[ResourceExecution],
    response: Response,
    authorization: str | None = Header(default=None),
) -> RequestResourceReconciliationResult:
    response.headers.update(_NO_STORE_HEADERS)
    _authorize_worker(authorization)
    result = await execution.request_resource_reconciliation(request)
    if result.is_fail:
        raise HTTPException(
            status_code=503,
            detail="Resource provider reconciliation is temporarily unavailable",
            headers=_NO_STORE_HEADERS,
        )
    return result.value


@router.post(
    "/internal/environments/{project_id}/{instance_id}/cleanup",
    response_model=EnvironmentCleanupRequested,
)
@inject
async def request_environment_cleanup(
    project_id: UUID,
    instance_id: UUID,
    execution: FromDishka[EnvironmentExecution],
    response: Response,
    authorization: str | None = Header(default=None),
) -> EnvironmentCleanupRequested:
    response.headers.update(_NO_STORE_HEADERS)
    _authorize_worker(authorization)
    result = await execution.request_environment_cleanup(
        project_id=project_id, instance_id=instance_id
    )
    if result.is_fail:
        raise HTTPException(
            status_code=503,
            detail="Environment cleanup request is temporarily unavailable",
            headers=_NO_STORE_HEADERS,
        )
    return result.value


@router.post("/internal/environments/expire", response_model=ExpireEnvironmentInstancesResult)
@inject
async def expire_environment_instances(
    execution: FromDishka[EnvironmentExecution],
    response: Response,
    authorization: str | None = Header(default=None),
) -> ExpireEnvironmentInstancesResult:
    response.headers.update(_NO_STORE_HEADERS)
    _authorize_worker(authorization)
    result = await execution.expire_environment_instances()
    if result.is_fail:
        raise HTTPException(
            status_code=503,
            detail="Environment lease expiration is temporarily unavailable",
            headers=_NO_STORE_HEADERS,
        )
    return result.value


@router.post("/internal/deployments/database-context", response_model=DatabaseRuntimeContext)
@inject
async def deployment_database_context(
    request: DatabaseRuntimeContextRequest,
    execution: FromDishka[ResourceExecution],
    response: Response,
    authorization: str | None = Header(default=None),
) -> DatabaseRuntimeContext:
    response.headers.update(_NO_STORE_HEADERS)
    settings = WorkerContextSettings()
    if not settings.deployment_provider_enabled:
        raise HTTPException(
            status_code=503,
            detail="Deployment execution is disabled",
            headers=_NO_STORE_HEADERS,
        )
    _authorize_worker(authorization)
    result = await execution.get_database_runtime_context(request)
    if result.is_fail:
        error = result.failure.error
        if isinstance(error, HubApplicationError) and error.kind == "not_found":
            raise HTTPException(status_code=404, detail=error.message, headers=_NO_STORE_HEADERS)
        raise HTTPException(
            status_code=409,
            detail="Deployment database access is unavailable",
            headers=_NO_STORE_HEADERS,
        )
    return result.value
