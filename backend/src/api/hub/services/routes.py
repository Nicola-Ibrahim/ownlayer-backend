"""Manage deployable services associated with connected repositories."""

from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter

from api.core.dependencies import Credentials
from api.core.errors import error_responses, raise_application_error
from api.core.pagination import PageCursor, PageLimit, decode_cursor, encode_cursor
from api.hub.services.schemas import ServiceBody, ServicePage
from hub.application.services.create_service import CreateServiceCommand, ServiceResult
from hub.application.services.get_service import GetServiceQuery, GetServiceResult
from hub.application.services.list_services import ListServicesQuery
from hub.application.services.update_service import UpdateServiceCommand, UpdateServiceResult
from hub.infra.facade import HubFacade

router = APIRouter(tags=["services"])


@router.post(
    "/projects/{project_id}/services",
    response_model=ServiceResult,
    status_code=201,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
)
@inject
async def create_service(
    project_id: UUID,
    body: ServiceBody,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> ServiceResult:
    command = CreateServiceCommand(
        project_id=project_id,
        source_repository_id=body.source_repository_id,
        specification=body.specification,
    )
    result = await module.execute(command)
    return result.on_match(lambda value: value, raise_application_error)


@router.put(
    "/projects/{project_id}/services/{service_id}",
    response_model=ServiceResult,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
)
@inject
async def update_service(
    project_id: UUID,
    service_id: UUID,
    body: ServiceBody,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> UpdateServiceResult:
    command = UpdateServiceCommand(
        project_id=project_id,
        service_id=service_id,
        source_repository_id=body.source_repository_id,
        specification=body.specification,
    )
    result = await module.execute(command)
    return result.on_match(lambda value: value, raise_application_error)


@router.get(
    "/projects/{project_id}/services",
    response_model=ServicePage,
    responses=error_responses(400, 401, 403, 404, 422, 503),
)
@inject
async def list_services(
    project_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    limit: PageLimit = 50,
    cursor: PageCursor = None,
) -> ServicePage:
    after = decode_cursor(cursor, UUID)
    result = await module.query(
        ListServicesQuery(
            project_id=project_id,
            after=after[0] if after else None,
            limit=limit,
        )
    )
    return result.on_match(
        lambda value: ServicePage(
            items=[
                ServiceResult.model_validate(item, from_attributes=True) for item in value.items
            ],
            next_cursor=(
                encode_cursor(str(value.items[-1].service_id))
                if value.has_more and value.items
                else None
            ),
        ),
        raise_application_error,
    )


@router.get(
    "/projects/{project_id}/services/{service_id}",
    response_model=ServiceResult,
    responses=error_responses(401, 403, 404, 422, 503),
)
@inject
async def get_service(
    project_id: UUID,
    service_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> GetServiceResult:
    result = await module.query(GetServiceQuery(project_id=project_id, service_id=service_id))
    return result.on_match(lambda value: value, raise_application_error)
