"""List Terraform stacks owned by an organization."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.infrastructure.terraform.create_terraform_stack import (
    TerraformStackResult,
    terraform_stack_result,
)
from hub.application.interfaces.infrastructure import TerraformStackRepository


class ListTerraformStacksResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    items: tuple[TerraformStackResult, ...]
    has_more: bool


class ListTerraformStacksQuery(BaseModel, Query[ListTerraformStacksResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="infrastructure.terraform.list", resource="terraform_stack"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    organization_id: UUID
    after: tuple[datetime, UUID] | None = None
    limit: int = Field(default=50, ge=1, le=100)


@query_handler(ListTerraformStacksQuery)
class ListTerraformStacksHandler:
    def __init__(self, stacks: TerraformStackRepository) -> None:
        self._stacks = stacks

    async def execute(self, query: ListTerraformStacksQuery) -> ListTerraformStacksResult:
        stacks = await self._stacks.list(
            organization_id=query.organization_id,
            after=query.after,
            limit=query.limit + 1,
        )
        return ListTerraformStacksResult(
            items=tuple(terraform_stack_result(stack) for stack in stacks[: query.limit]),
            has_more=len(stacks) > query.limit,
        )
