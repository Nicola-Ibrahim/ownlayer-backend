"""Private Worker context and maintenance endpoints for resource execution."""

from typing import Annotated
from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Depends

from api.internal.auth import worker_authentication
from api.internal.responses import context_result, result_or_unavailable
from hub.application.environments.delete_instance import (
    EnvironmentCleanupRequested,
    RequestEnvironmentCleanupCommand,
)
from hub.application.environments.expire_instances import (
    ExpireEnvironmentInstancesCommand,
    ExpireEnvironmentInstancesResult,
)
from hub.application.resources.expire_resource_leases import (
    ExpireResourceLeasesCommand,
    ExpireResourceLeasesResult,
)
from hub.application.resources.get_database_runtime_context import GetDatabaseRuntimeContextCommand
from hub.application.resources.get_resource_execution_context import (
    GetResourceExecutionContextCommand,
)
from hub.application.resources.request_reconciliation import (
    RequestResourceReconciliationCommand,
    RequestResourceReconciliationResult,
)
from hub.contracts import HubFacade
from ownlayer_contracts.resources import (
    DatabaseRuntimeContext,
    DatabaseRuntimeContextRequest,
    ResourceExecutionContext,
    ResourceExecutionContextRequest,
    ResourceReconciliationRequest,
)

router = APIRouter()
_resource_worker = worker_authentication(
    "resource_execution_enabled", "Resource execution is disabled"
)
_deployment_worker = worker_authentication(
    "deployment_provider_enabled", "Deployment execution is disabled"
)


@router.post("/internal/resource-operations/context", response_model=ResourceExecutionContext)
@inject
async def resource_execution_context(
    request: ResourceExecutionContextRequest,
    facade: FromDishka[HubFacade],
    _worker: Annotated[None, Depends(_resource_worker)],
) -> ResourceExecutionContext:
    return context_result(
        await facade.execute_internal(GetResourceExecutionContextCommand(request=request))
    )


@router.post("/internal/resource-leases/expire", response_model=ExpireResourceLeasesResult)
@inject
async def expire_resource_leases(
    facade: FromDishka[HubFacade],
    _worker: Annotated[None, Depends(_resource_worker)],
) -> ExpireResourceLeasesResult:
    return result_or_unavailable(
        await facade.execute_internal(ExpireResourceLeasesCommand()),
        "Resource lease expiration is temporarily unavailable",
    )


@router.post(
    "/internal/resource-operations/reconcile",
    response_model=RequestResourceReconciliationResult,
)
@inject
async def request_resource_reconciliation(
    request: ResourceReconciliationRequest,
    facade: FromDishka[HubFacade],
    _worker: Annotated[None, Depends(_resource_worker)],
) -> RequestResourceReconciliationResult:
    return result_or_unavailable(
        await facade.execute_internal(RequestResourceReconciliationCommand(request=request)),
        "Resource provider reconciliation is temporarily unavailable",
    )


@router.post(
    "/internal/environments/{project_id}/{instance_id}/cleanup",
    response_model=EnvironmentCleanupRequested,
)
@inject
async def request_environment_cleanup(
    project_id: UUID,
    instance_id: UUID,
    facade: FromDishka[HubFacade],
    _worker: Annotated[None, Depends(_resource_worker)],
) -> EnvironmentCleanupRequested:
    return result_or_unavailable(
        await facade.execute_internal(
            RequestEnvironmentCleanupCommand(project_id=project_id, instance_id=instance_id)
        ),
        "Environment cleanup request is temporarily unavailable",
    )


@router.post("/internal/environments/expire", response_model=ExpireEnvironmentInstancesResult)
@inject
async def expire_environment_instances(
    facade: FromDishka[HubFacade],
    _worker: Annotated[None, Depends(_resource_worker)],
) -> ExpireEnvironmentInstancesResult:
    return result_or_unavailable(
        await facade.execute_internal(ExpireEnvironmentInstancesCommand()),
        "Environment lease expiration is temporarily unavailable",
    )


@router.post("/internal/deployments/database-context", response_model=DatabaseRuntimeContext)
@inject
async def deployment_database_context(
    request: DatabaseRuntimeContextRequest,
    facade: FromDishka[HubFacade],
    _worker: Annotated[None, Depends(_deployment_worker)],
) -> DatabaseRuntimeContext:
    return context_result(
        await facade.execute_internal(GetDatabaseRuntimeContextCommand(request=request))
    )
