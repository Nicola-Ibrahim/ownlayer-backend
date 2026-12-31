"""Read an organization-owned Terraform stack."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Query, query_handler
from hub.application.infrastructure.terraform.create_terraform_stack import (
    TerraformStackResult,
    terraform_stack_result,
)
from hub.application.interfaces.infrastructure import TerraformStackRepository
from hub.application.shared.errors import HubApplicationError


class GetTerraformStackQuery(BaseModel, Query[TerraformStackResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="infrastructure.terraform.read", resource="terraform_stack"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    organization_id: UUID
    stack_id: UUID


@query_handler(GetTerraformStackQuery)
class GetTerraformStackHandler:
    def __init__(self, stacks: TerraformStackRepository) -> None:
        self._stacks = stacks

    async def execute(self, query: GetTerraformStackQuery) -> TerraformStackResult:
        stack = await self._stacks.get(
            organization_id=query.organization_id,
            stack_id=query.stack_id,
        )
        if stack is None:
            raise HubApplicationError(
                "not_found", "Terraform stack was not found", kind="not_found"
            )
        return terraform_stack_result(stack)
