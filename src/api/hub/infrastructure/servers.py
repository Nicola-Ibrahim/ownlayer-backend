"""Organization-scoped customer VPS onboarding endpoints."""

from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from api.core.dependencies import Credentials
from api.core.errors import error_responses, raise_application_error
from hub.application.infrastructure.servers.configure import (
    ConfigureServerCommand,
    ServerConfigurationResult,
)
from hub.application.infrastructure.servers.disconnect import DisconnectServerCommand
from hub.application.infrastructure.servers.queries import (
    GetServerConfigurationQuery,
    GetServerQuery,
    GetServerVerificationQuery,
    ListServersQuery,
)
from hub.application.infrastructure.servers.register import (
    CustomerVpsResult,
    RegisterServerCommand,
)
from hub.application.infrastructure.servers.verify import (
    ServerVerificationResult,
    VerifyServerCommand,
)
from hub.application.interfaces.infrastructure import MAX_SSH_PRIVATE_KEY_LENGTH
from hub.contracts import HubFacade

router = APIRouter(tags=["infrastructure"])


class RegisterServerBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(min_length=1, max_length=100)
    hostname: str = Field(min_length=1, max_length=253)
    port: int = Field(default=22, ge=1, le=65535)
    username: str = Field(min_length=1, max_length=32)
    host_key_fingerprint: str = Field(pattern=r"^SHA256:[A-Za-z0-9+/]{43}$")
    private_key: SecretStr = Field(max_length=MAX_SSH_PRIVATE_KEY_LENGTH, repr=False)


@router.post(
    "/organizations/{organization_id}/servers",
    operation_id="register_server",
    response_model=CustomerVpsResult,
    status_code=201,
    responses=error_responses(400, 401, 403, 409, 422, 503),
)
@inject
async def register_server(
    organization_id: UUID,
    body: RegisterServerBody,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> CustomerVpsResult:
    command = RegisterServerCommand(organization_id=organization_id, **body.model_dump())
    result = await module.execute(command)
    return result.on_match(lambda value: value, raise_application_error)


@router.get(
    "/organizations/{organization_id}/servers",
    operation_id="list_servers",
    response_model=list[CustomerVpsResult],
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def list_servers(
    organization_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> list[CustomerVpsResult]:
    result = await module.query(ListServersQuery(organization_id=organization_id))
    return result.on_match(lambda value: list(value.items), raise_application_error)


@router.get(
    "/organizations/{organization_id}/servers/{server_id}",
    operation_id="get_server",
    response_model=CustomerVpsResult,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def get_server(
    organization_id: UUID,
    server_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> CustomerVpsResult:
    result = await module.query(
        GetServerQuery(organization_id=organization_id, server_id=server_id)
    )
    return result.on_match(lambda value: value, raise_application_error)


@router.post(
    "/organizations/{organization_id}/servers/{server_id}/verification",
    operation_id="verify_server",
    response_model=ServerVerificationResult,
    status_code=202,
    responses=error_responses(401, 403, 404, 409, 422, 503),
)
@inject
async def verify_server(
    organization_id: UUID,
    server_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> ServerVerificationResult:
    result = await module.execute(
        VerifyServerCommand(organization_id=organization_id, server_id=server_id)
    )
    return result.on_match(lambda value: value, raise_application_error)


@router.get(
    "/organizations/{organization_id}/servers/{server_id}/verification",
    operation_id="get_server_verification",
    response_model=ServerVerificationResult,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def get_server_verification(
    organization_id: UUID,
    server_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> ServerVerificationResult:
    result = await module.query(
        GetServerVerificationQuery(organization_id=organization_id, server_id=server_id)
    )
    return result.on_match(lambda value: value, raise_application_error)


@router.post(
    "/organizations/{organization_id}/servers/{server_id}/configuration",
    operation_id="configure_server",
    response_model=ServerConfigurationResult,
    status_code=202,
    responses=error_responses(401, 403, 404, 409, 422, 503),
)
@inject
async def configure_server(
    organization_id: UUID,
    server_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> ServerConfigurationResult:
    result = await module.execute(
        ConfigureServerCommand(organization_id=organization_id, server_id=server_id)
    )
    return result.on_match(lambda value: value, raise_application_error)


@router.get(
    "/organizations/{organization_id}/servers/{server_id}/configuration",
    operation_id="get_server_configuration",
    response_model=ServerConfigurationResult,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def get_server_configuration(
    organization_id: UUID,
    server_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> ServerConfigurationResult:
    result = await module.query(
        GetServerConfigurationQuery(organization_id=organization_id, server_id=server_id)
    )
    return result.on_match(lambda value: value, raise_application_error)


@router.delete(
    "/organizations/{organization_id}/servers/{server_id}",
    operation_id="disconnect_server",
    response_model=CustomerVpsResult,
    responses=error_responses(401, 403, 404, 409, 422, 503),
)
@inject
async def disconnect_server(
    organization_id: UUID,
    server_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> CustomerVpsResult:
    result = await module.execute(
        DisconnectServerCommand(organization_id=organization_id, server_id=server_id)
    )
    return result.on_match(lambda value: value, raise_application_error)
