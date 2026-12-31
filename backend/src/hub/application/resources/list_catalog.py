"""List approved resource options for a project."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.resources.catalog import ApprovedResourceCatalog, CatalogResult


class ListCatalogQuery(BaseModel, Query[CatalogResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="resources.catalog.list", resource="catalog"
    )

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID


@query_handler(ListCatalogQuery)
class ListCatalogHandler:
    def __init__(self, catalog: ApprovedResourceCatalog) -> None:
        self._catalog = catalog

    async def execute(self, query: ListCatalogQuery) -> CatalogResult:
        return CatalogResult(
            project_id=query.project_id,
            templates=self._catalog.options,
            virtual_machines=self._catalog.virtual_machines,
        )
