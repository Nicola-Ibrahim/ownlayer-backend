"""Read an organization-owned Terraform run."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.infrastructure.terraform.request_terraform_plan import (
    TerraformRunResult,
    terraform_run_result,
)
from hub.application.interfaces.infrastructure import TerraformRunRepository
from hub.application.shared.errors import HubApplicationError


class GetTerraformRunQuery(BaseModel, Query[TerraformRunResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="infrastructure.terraform.run.read", resource="terraform_stack"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    organization_id: UUID
    stack_id: UUID
    run_id: UUID


@query_handler(GetTerraformRunQuery)
class GetTerraformRunHandler:
    def __init__(self, runs: TerraformRunRepository) -> None:
        self._runs = runs

    async def execute(self, query: GetTerraformRunQuery) -> TerraformRunResult:
        run = await self._runs.get(
            organization_id=query.organization_id,
            run_id=query.run_id,
        )
        if run is None or run.stack_id != query.stack_id:
            raise HubApplicationError("not_found", "Terraform run was not found", kind="not_found")
        return terraform_run_result(run)
