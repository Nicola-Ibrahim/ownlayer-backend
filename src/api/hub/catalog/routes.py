"""Approved resource catalog routes."""

from dataclasses import asdict
from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter

from api.core.dependencies import ProjectCredentials
from api.core.errors import error_responses, raise_application_error
from api.hub.catalog.schemas import (
    CatalogResponse,
    PostgresOptionView,
    VirtualMachineOptionView,
)
from hub.application.resources.catalog import ListCatalogQuery
from hub.contracts import HubFacade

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
    project_id: UUID, _credentials: ProjectCredentials, module: FromDishka[HubFacade]
) -> CatalogResponse:
    query = ListCatalogQuery(project_id=project_id)
    result = await module.query(query)
    return result.on_match(
        lambda catalog: CatalogResponse(
            project_id=catalog.project_id,
            templates=[
                PostgresOptionView.model_validate(asdict(option)) for option in catalog.templates
            ],
            virtual_machines=[
                VirtualMachineOptionView.model_validate(
                    {
                        key: value
                        for key, value in asdict(option).items()
                        if key not in {"image_id", "image_owner_id", "network_profile_id"}
                    }
                )
                for option in catalog.virtual_machines
            ],
            message=catalog.message,
        ),
        raise_application_error,
    )
