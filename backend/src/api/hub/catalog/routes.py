"""Approved resource catalog routes."""

from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter

from api.core.dependencies import Credentials
from api.core.errors import error_responses, raise_application_error
from api.hub.catalog.schemas import (
    CatalogResponse,
    PostgresOptionView,
    VirtualMachineOptionView,
)
from hub.application.resources.list_catalog import ListCatalogQuery
from hub.infra.facade import HubFacade

router = APIRouter(prefix="/projects/{project_id}")


@router.get(
    "/catalog",
    operation_id="list_resource_catalog",
    response_model=CatalogResponse,
    responses=error_responses(400, 401, 403, 409, 422, 503),
    tags=["catalog"],
)
@inject
async def list_resource_catalog(
    project_id: UUID, _credentials: Credentials, module: FromDishka[HubFacade]
) -> CatalogResponse:
    query = ListCatalogQuery(project_id=project_id)
    result = await module.query(query)
    return result.on_match(
        lambda catalog: CatalogResponse(
            project_id=catalog.project_id,
            templates=[PostgresOptionView.model_validate(option) for option in catalog.templates],
            virtual_machines=[
                VirtualMachineOptionView.model_validate(option)
                for option in catalog.virtual_machines
            ],
            message=catalog.message,
        ),
        raise_application_error,
    )
