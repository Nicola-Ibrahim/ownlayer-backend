"""Private service-only API for accepted hosting execution inputs."""

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Header, HTTPException, Response

from api.internal_server_verification import WorkerContextSettings, _authenticate_worker
from backend_core.authorization.contracts import AuthorizationDenied
from backend_core.result import Result
from hub.application.shared.errors import HubApplicationError
from hub.hosting_execution_contracts import HostingExecution
from ownlayer_contracts.hosting import (
    HostingConfigurationPublicationExecutionContext,
    HostingDeliveryConfigurationExecutionContext,
    HostingDisconnectionExecutionContext,
    HostingExecutionContextRequest,
)

router = APIRouter()


@router.post(
    "/internal/hosting/configuration-publication/context",
    response_model=HostingConfigurationPublicationExecutionContext,
)
@inject
async def hosting_configuration_publication_context(
    request: HostingExecutionContextRequest,
    execution: FromDishka[HostingExecution],
    response: Response,
    authorization: str | None = Header(default=None),
) -> HostingConfigurationPublicationExecutionContext:
    _require_hosting_enabled(response)
    await _authenticate_worker(authorization)
    result = await execution.get_hosting_configuration_publication_context(request)
    return _context_result(result)


@router.post(
    "/internal/hosting/delivery-configuration/context",
    response_model=HostingDeliveryConfigurationExecutionContext,
)
@inject
async def hosting_delivery_configuration_context(
    request: HostingExecutionContextRequest,
    execution: FromDishka[HostingExecution],
    response: Response,
    authorization: str | None = Header(default=None),
) -> HostingDeliveryConfigurationExecutionContext:
    _require_hosting_enabled(response)
    await _authenticate_worker(authorization)
    result = await execution.get_hosting_delivery_configuration_context(request)
    return _context_result(result)


@router.post(
    "/internal/hosting/disconnection/context",
    response_model=HostingDisconnectionExecutionContext,
)
@inject
async def hosting_disconnection_context(
    request: HostingExecutionContextRequest,
    execution: FromDishka[HostingExecution],
    response: Response,
    authorization: str | None = Header(default=None),
) -> HostingDisconnectionExecutionContext:
    _require_hosting_enabled(response)
    await _authenticate_worker(authorization)
    result = await execution.get_hosting_disconnection_context(request)
    return _context_result(result)


def _require_hosting_enabled(response: Response) -> None:
    response.headers.update({"Cache-Control": "no-store", "Pragma": "no-cache"})
    if not WorkerContextSettings().hosting_execution_enabled:
        raise HTTPException(
            status_code=503,
            detail="Hosting execution is disabled",
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )


def _context_result[ContextT](result: Result[ContextT]) -> ContextT:
    if result.is_ok:
        return result.value
    error = result.failure.error
    if isinstance(error, AuthorizationDenied):
        status = 403
        detail = "Execution context is unavailable"
    elif isinstance(error, HubApplicationError):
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
        detail = error.message
    else:
        status = 503
        detail = "Execution context is temporarily unavailable"
    raise HTTPException(
        status_code=status,
        detail=detail,
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )
