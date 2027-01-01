"""Private Worker context endpoints for hosting execution."""

from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Depends

from api.internal.auth import worker_authentication
from api.internal.responses import context_result
from hub.application.hosting.get_execution_context import (
    GetHostingConfigurationPublicationContextCommand,
    GetHostingDeliveryConfigurationContextCommand,
    GetHostingDisconnectionContextCommand,
)
from hub.contracts import HubFacade
from ownlayer_contracts.hosting import (
    HostingConfigurationPublicationExecutionContext,
    HostingDeliveryConfigurationExecutionContext,
    HostingDisconnectionExecutionContext,
    HostingExecutionContextRequest,
)

router = APIRouter()
_worker = worker_authentication("hosting_execution_enabled", "Hosting execution is disabled")


@router.post(
    "/internal/hosting/configuration-publication/context",
    response_model=HostingConfigurationPublicationExecutionContext,
)
@inject
async def hosting_configuration_publication_context(
    request: HostingExecutionContextRequest,
    facade: FromDishka[HubFacade],
    _authorized_worker: Annotated[None, Depends(_worker)],
) -> HostingConfigurationPublicationExecutionContext:
    command = GetHostingConfigurationPublicationContextCommand(request=request)
    return context_result(await facade.execute_internal(command))


@router.post(
    "/internal/hosting/delivery-configuration/context",
    response_model=HostingDeliveryConfigurationExecutionContext,
)
@inject
async def hosting_delivery_configuration_context(
    request: HostingExecutionContextRequest,
    facade: FromDishka[HubFacade],
    _authorized_worker: Annotated[None, Depends(_worker)],
) -> HostingDeliveryConfigurationExecutionContext:
    command = GetHostingDeliveryConfigurationContextCommand(request=request)
    return context_result(await facade.execute_internal(command))


@router.post(
    "/internal/hosting/disconnection/context",
    response_model=HostingDisconnectionExecutionContext,
)
@inject
async def hosting_disconnection_context(
    request: HostingExecutionContextRequest,
    facade: FromDishka[HubFacade],
    _authorized_worker: Annotated[None, Depends(_worker)],
) -> HostingDisconnectionExecutionContext:
    command = GetHostingDisconnectionContextCommand(request=request)
    return context_result(await facade.execute_internal(command))
