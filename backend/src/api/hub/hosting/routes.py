"""Read and configure durable project onboarding."""

from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Request, Response, status

from api.core.dependencies import Credentials
from api.core.errors import error_responses, raise_application_error
from api.hub.hosting.schemas import (
    ConfigureDeploymentEnvironmentsBody,
    SelectHostingBlueprintBody,
)
from hub.application.hosting.accept_merged_configuration import (
    AcceptMergedConfigurationCommand,
    AcceptMergedConfigurationResult,
)
from hub.application.hosting.configure_deployment_environments import (
    ConfigureDeploymentEnvironmentsCommand,
    ConfigureDeploymentEnvironmentsResult,
)
from hub.application.hosting.disconnect_delivery import (
    DisconnectDeliveryCommand,
    DisconnectDeliveryResult,
)
from hub.application.hosting.get_configuration_pull_request_status import (
    ConfigurationPullRequestStatusResult,
    GetConfigurationPullRequestStatusQuery,
)
from hub.application.hosting.get_project_onboarding import (
    GetProjectOnboardingQuery,
    ProjectOnboardingResult,
)
from hub.application.hosting.list_hosting_blueprints import (
    HostingBlueprintResult,
    ListHostingBlueprintsQuery,
)
from hub.application.hosting.propose_hosting_configuration import (
    ProposeHostingConfigurationCommand,
    ProposeHostingConfigurationResult,
)
from hub.application.hosting.select_hosting_blueprint import (
    SelectHostingBlueprintCommand,
    SelectHostingBlueprintResult,
)
from hub.infra.facade import HubFacade

router = APIRouter(tags=["onboarding"])


@router.get(
    "/projects/{project_id}/hosting-blueprints",
    response_model=list[HostingBlueprintResult],
    responses=error_responses(401, 403, 422, 503),
)
@inject
async def list_hosting_blueprints(
    project_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> list[HostingBlueprintResult]:
    query = ListHostingBlueprintsQuery(project_id=project_id)
    result = await module.query(query)
    return result.on_match(lambda value: list(value.items), raise_application_error)


@router.get(
    "/projects/{project_id}/onboarding",
    response_model=ProjectOnboardingResult,
    responses=error_responses(401, 403, 404, 422, 503),
)
@inject
async def get_project_onboarding(
    project_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> ProjectOnboardingResult:
    query = GetProjectOnboardingQuery(project_id=project_id)
    result = await module.query(query)
    return result.on_match(lambda value: value, raise_application_error)


@router.get(
    "/projects/{project_id}/onboarding/configuration",
    response_model=ConfigurationPullRequestStatusResult,
    responses=error_responses(401, 403, 404, 409, 422, 503),
)
@inject
async def get_configuration_pull_request_status(
    project_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> ConfigurationPullRequestStatusResult:
    query = GetConfigurationPullRequestStatusQuery(project_id=project_id)
    result = await module.query(query)
    return result.on_match(lambda value: value, raise_application_error)


@router.put(
    "/projects/{project_id}/onboarding/blueprint",
    response_model=SelectHostingBlueprintResult,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
)
@inject
async def select_hosting_blueprint(
    project_id: UUID,
    body: SelectHostingBlueprintBody,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> SelectHostingBlueprintResult:
    command = SelectHostingBlueprintCommand(
        project_id=project_id,
        blueprint_id=body.blueprint_id,
        blueprint_version=body.blueprint_version,
        service_id=body.service_id,
        source_preparation_id=body.source_preparation_id,
        development_environment_id=body.development_environment_id,
        production_environment_id=body.production_environment_id,
        development_server_id=body.development_server_id,
        production_server_id=body.production_server_id,
        development_domain=body.development_domain,
        production_domain=body.production_domain,
    )
    result = await module.execute(command)
    return result.on_match(lambda value: value, raise_application_error)


@router.post(
    "/projects/{project_id}/onboarding/configuration",
    response_model=ProposeHostingConfigurationResult,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **error_responses(400, 401, 403, 404, 409, 422, 503),
        202: {"headers": {"Location": {"schema": {"type": "string"}}}},
    },
)
@inject
async def propose_hosting_configuration(
    project_id: UUID,
    request: Request,
    response: Response,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> ProposeHostingConfigurationResult:
    command = ProposeHostingConfigurationCommand(project_id=project_id)
    result = await module.execute(command)
    accepted = result.on_match(lambda value: value, raise_application_error)
    response.headers["Location"] = str(
        request.url_for("get_project_onboarding", project_id=str(project_id))
    )
    return accepted


@router.post(
    "/projects/{project_id}/onboarding/configuration/accept",
    response_model=AcceptMergedConfigurationResult,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
)
@inject
async def accept_merged_configuration(
    project_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> AcceptMergedConfigurationResult:
    command = AcceptMergedConfigurationCommand(project_id=project_id)
    result = await module.execute(command)
    return result.on_match(lambda value: value, raise_application_error)


@router.put(
    "/projects/{project_id}/onboarding/delivery",
    response_model=ConfigureDeploymentEnvironmentsResult,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **error_responses(400, 401, 403, 404, 409, 422, 503),
        202: {"headers": {"Location": {"schema": {"type": "string"}}}},
    },
)
@inject
async def configure_deployment_environments(
    project_id: UUID,
    body: ConfigureDeploymentEnvironmentsBody,
    request: Request,
    response: Response,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> ConfigureDeploymentEnvironmentsResult:
    command = ConfigureDeploymentEnvironmentsCommand(
        project_id=project_id,
        production_reviewer_ids=body.production_reviewer_ids,
    )
    result = await module.execute(command)
    accepted = result.on_match(lambda value: value, raise_application_error)
    response.headers["Location"] = str(
        request.url_for("get_project_onboarding", project_id=str(project_id))
    )
    return accepted


@router.delete(
    "/projects/{project_id}/onboarding/delivery",
    response_model=DisconnectDeliveryResult,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **error_responses(401, 403, 404, 409, 422, 503),
        202: {"headers": {"Location": {"schema": {"type": "string"}}}},
    },
)
@inject
async def disconnect_delivery_management(
    project_id: UUID,
    request: Request,
    response: Response,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> DisconnectDeliveryResult:
    command = DisconnectDeliveryCommand(project_id=project_id)
    result = await module.execute(command)
    accepted = result.on_match(lambda value: value, raise_application_error)
    response.headers["Location"] = str(
        request.url_for("get_project_onboarding", project_id=str(project_id))
    )
    return accepted
