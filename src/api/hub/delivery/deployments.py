"""Project-scoped workflow and deployment routes backed by GitHub Actions."""

from typing import Annotated
from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter, Query, status

from api.core.dependencies import ProjectCredentials
from api.core.errors import error_responses, raise_application_error
from api.hub.delivery.schemas import (
    DeploymentAcceptedView,
    DeploymentDeletionView,
    DeploymentLogsView,
    DeploymentRequest,
    DeploymentView,
    ManagedDeploymentView,
    PromoteDeploymentRequest,
)
from hub.application.delivery.deployments.delete import DeleteDeploymentCommand
from hub.application.delivery.deployments.promote import PromoteDeploymentCommand
from hub.application.delivery.deployments.provider_queries import (
    GetProviderDeploymentQuery,
    ListProviderDeploymentsQuery,
)
from hub.application.delivery.deployments.queries import (
    GetDeploymentLogsQuery,
    GetManagedDeploymentQuery,
    ListManagedDeploymentsQuery,
)
from hub.application.delivery.deployments.request import RequestDeploymentCommand
from hub.application.delivery.deployments.request_persistent import (
    RequestPersistentDeploymentCommand,
)
from hub.contracts import HubFacade

router = APIRouter()


@router.get(
    "/projects/{project_id}/repositories/{repository_id}/managed-deployments",
    response_model=list[ManagedDeploymentView],
    responses=error_responses(401, 403, 404, 422, 503),
)
@inject
async def list_managed_deployments(
    project_id: UUID,
    repository_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[ManagedDeploymentView]:
    query = ListManagedDeploymentsQuery(
        project_id=project_id,
        repository_id=repository_id,
        limit=limit,
    )
    result = await module.query(query)
    return result.on_match(
        lambda value: [
            ManagedDeploymentView.model_validate(item.model_dump()) for item in value.items
        ],
        raise_application_error,
    )


@router.get(
    "/projects/{project_id}/repositories/{repository_id}/managed-deployments/{deployment_id}",
    response_model=ManagedDeploymentView,
    responses=error_responses(401, 403, 404, 422, 503),
)
@inject
async def get_managed_deployment(
    project_id: UUID,
    repository_id: UUID,
    deployment_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> ManagedDeploymentView:
    query = GetManagedDeploymentQuery(
        project_id=project_id,
        repository_id=repository_id,
        deployment_id=deployment_id,
    )
    result = await module.query(query)
    return result.on_match(
        lambda value: ManagedDeploymentView.model_validate(value.model_dump()),
        raise_application_error,
    )


@router.get(
    "/projects/{project_id}/repositories/{repository_id}/managed-deployments/{deployment_id}/logs",
    response_model=DeploymentLogsView,
    responses=error_responses(401, 403, 404, 422, 503),
)
@inject
async def get_managed_deployment_logs(
    project_id: UUID,
    repository_id: UUID,
    deployment_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> DeploymentLogsView:
    query = GetDeploymentLogsQuery(
        project_id=project_id,
        repository_id=repository_id,
        deployment_id=deployment_id,
    )
    result = await module.query(query)
    return result.on_match(
        lambda value: DeploymentLogsView.model_validate(value.model_dump()),
        raise_application_error,
    )


@router.delete(
    "/projects/{project_id}/deployments/{deployment_id}",
    response_model=DeploymentDeletionView,
    status_code=status.HTTP_202_ACCEPTED,
    responses=error_responses(401, 403, 404, 409, 422, 503),
)
@inject
async def delete_managed_deployment(
    project_id: UUID,
    deployment_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> DeploymentDeletionView:
    command = DeleteDeploymentCommand(project_id=project_id, deployment_id=deployment_id)
    result = await module.execute(command)
    return result.on_match(
        lambda value: DeploymentDeletionView.model_validate(value.model_dump()),
        raise_application_error,
    )


@router.post(
    "/projects/{project_id}/repositories/{repository_id}/builds/{build_id}/deployments",
    response_model=DeploymentAcceptedView,
    status_code=status.HTTP_202_ACCEPTED,
    responses=error_responses(401, 403, 404, 409, 422, 503),
)
@inject
async def request_managed_deployment(
    project_id: UUID,
    repository_id: UUID,
    build_id: UUID,
    request: DeploymentRequest,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> DeploymentAcceptedView:
    command = RequestDeploymentCommand(
        project_id=project_id,
        repository_id=repository_id,
        build_id=build_id,
        **request.model_dump(),
    )
    result = await module.execute(command)
    return result.on_match(
        lambda value: DeploymentAcceptedView.model_validate(value.model_dump()),
        raise_application_error,
    )


@router.post(
    "/projects/{project_id}/repositories/{repository_id}/services/{service_id}/builds/{build_id}/environments/{environment_id}/deployments",
    response_model=DeploymentAcceptedView,
    status_code=status.HTTP_202_ACCEPTED,
    responses=error_responses(401, 403, 404, 409, 422, 503),
)
@inject
async def request_persistent_deployment(
    project_id: UUID,
    repository_id: UUID,
    service_id: UUID,
    build_id: UUID,
    environment_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> DeploymentAcceptedView:
    command = RequestPersistentDeploymentCommand(
        project_id=project_id,
        repository_id=repository_id,
        service_id=service_id,
        build_id=build_id,
        environment_id=environment_id,
    )
    result = await module.execute(command)
    return result.on_match(
        lambda value: DeploymentAcceptedView.model_validate(value.model_dump()),
        raise_application_error,
    )


@router.post(
    "/projects/{project_id}/deployments/{deployment_id}/promote",
    response_model=DeploymentAcceptedView,
    status_code=status.HTTP_202_ACCEPTED,
    responses=error_responses(401, 403, 404, 409, 422, 503),
)
@inject
async def promote_deployment(
    project_id: UUID,
    deployment_id: UUID,
    request: PromoteDeploymentRequest,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> DeploymentAcceptedView:
    command = PromoteDeploymentCommand(
        project_id=project_id,
        deployment_id=deployment_id,
        production_environment_id=request.production_environment_id,
    )
    result = await module.execute(command)
    return result.on_match(
        lambda value: DeploymentAcceptedView.model_validate(value.model_dump()),
        raise_application_error,
    )


@router.get(
    "/projects/{project_id}/repositories/{repository_id}/deployments",
    response_model=list[DeploymentView],
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def list_deployments(
    project_id: UUID,
    repository_id: UUID,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> list[DeploymentView]:
    query = ListProviderDeploymentsQuery(project_id=project_id, repository_id=repository_id)
    result = await module.query(query)
    return result.on_match(
        lambda result: [
            DeploymentView.model_validate(value.model_dump()) for value in result.items
        ],
        raise_application_error,
    )


@router.get(
    "/projects/{project_id}/repositories/{repository_id}/deployments/{deployment_id}",
    response_model=DeploymentView,
    responses=error_responses(401, 403, 404, 503),
)
@inject
async def get_deployment(
    project_id: UUID,
    repository_id: UUID,
    deployment_id: str,
    _credentials: ProjectCredentials,
    module: FromDishka[HubFacade],
) -> DeploymentView:
    query = GetProviderDeploymentQuery(
        project_id=project_id,
        repository_id=repository_id,
        deployment_id=deployment_id,
    )
    result = await module.query(query)
    return result.on_match(
        lambda value: DeploymentView.model_validate(value.model_dump()), raise_application_error
    )
