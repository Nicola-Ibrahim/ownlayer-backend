"""List runs for an organization-owned Terraform stack."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.infrastructure.terraform.request_terraform_plan import (
    TerraformRunResult,
    terraform_run_result,
)
from hub.application.interfaces.infrastructure import TerraformRunRepository


class ListTerraformRunsResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[TerraformRunResult, ...]
    has_more: bool


class ListTerraformRunsQuery(BaseModel, Query[ListTerraformRunsResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="infrastructure.terraform.run.list", resource="terraform_stack"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    organization_id: UUID
    stack_id: UUID
    after: tuple[datetime, UUID] | None = None
    limit: int = Field(default=50, ge=1, le=100)


@query_handler(ListTerraformRunsQuery)
class ListTerraformRunsHandler:
    def __init__(self, runs: TerraformRunRepository) -> None:
        self._runs = runs

    async def execute(self, query: ListTerraformRunsQuery) -> ListTerraformRunsResult:
        runs = await self._runs.list_for_stack(
            organization_id=query.organization_id,
            stack_id=query.stack_id,
            after=query.after,
            limit=query.limit + 1,
        )
        return ListTerraformRunsResult(
            items=tuple(terraform_run_result(run) for run in runs[: query.limit]),
            has_more=len(runs) > query.limit,
        )
