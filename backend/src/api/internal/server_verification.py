"""Private Worker context endpoints for server and Terraform execution."""

from typing import Annotated

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Depends

from api.internal.auth import worker_authentication
from api.internal.responses import context_result
from hub.application.infrastructure.servers.get_server_verification_context import (
    GetServerVerificationContextCommand,
)
from hub.application.infrastructure.worker_execution_context import (
    GetHostingServerCredentialContextCommand,
    GetServerConfigurationContextCommand,
    GetTerraformExecutionContextCommand,
)
from hub.contracts import HubFacade
from ownlayer_contracts.infrastructure import (
    HostingServerCredentialContext,
    HostingServerCredentialContextRequest,
    ServerConfigurationContext,
    ServerConfigurationContextRequest,
    ServerVerificationContext,
    ServerVerificationContextRequest,
    TerraformExecutionContext,
    TerraformExecutionContextRequest,
)

router = APIRouter()


@router.post("/internal/server-verifications/context", response_model=ServerVerificationContext)
@inject
async def server_verification_context(
    request: ServerVerificationContextRequest,
    facade: FromDishka[HubFacade],
    _worker: Annotated[
        None,
        Depends(
            worker_authentication(
                "server_verification_execution_enabled", "Server verification is disabled"
            )
        ),
    ],
) -> ServerVerificationContext:
    command = GetServerVerificationContextCommand(
        operation_id=request.operation_id,
        generation=request.generation,
        expected_server_version=request.expected_server_version,
    )
    return context_result(await facade.execute_internal(command))


@router.post("/internal/server-configurations/context", response_model=ServerConfigurationContext)
@inject
async def server_configuration_context(
    request: ServerConfigurationContextRequest,
    facade: FromDishka[HubFacade],
    _worker: Annotated[
        None,
        Depends(
            worker_authentication(
                "customer_server_execution_enabled", "Server configuration is disabled"
            )
        ),
    ],
) -> ServerConfigurationContext:
    return context_result(
        await facade.execute_internal(GetServerConfigurationContextCommand(request=request))
    )


@router.post(
    "/internal/hosting-deliveries/server-credential-context",
    response_model=HostingServerCredentialContext,
)
@inject
async def hosting_server_credential_context(
    request: HostingServerCredentialContextRequest,
    facade: FromDishka[HubFacade],
    _worker: Annotated[
        None,
        Depends(
            worker_authentication(
                "customer_server_execution_enabled", "Customer server execution is disabled"
            )
        ),
    ],
) -> HostingServerCredentialContext:
    return context_result(
        await facade.execute_internal(GetHostingServerCredentialContextCommand(request=request))
    )


@router.post("/internal/terraform-executions/context", response_model=TerraformExecutionContext)
@inject
async def terraform_execution_context(
    request: TerraformExecutionContextRequest,
    facade: FromDishka[HubFacade],
    _worker: Annotated[
        None,
        Depends(worker_authentication("terraform_execution_enabled", "Terraform is disabled")),
    ],
) -> TerraformExecutionContext:
    return context_result(
        await facade.execute_internal(GetTerraformExecutionContextCommand(request=request))
    )
