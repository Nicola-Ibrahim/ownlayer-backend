"""Read an organization-owned Terraform run and its redacted plan summary.."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.infrastructure.terraform.create_terraform_stack import (
    TerraformStackResult,
    terraform_stack_result,
)
from hub.application.infrastructure.terraform.request_terraform_plan import (
    TerraformRunResult,
    terraform_run_result,
)
from hub.application.interfaces.infrastructure import (
    TerraformRunRepository,
    TerraformStackRepository,
)
from hub.application.shared.errors import HubApplicationError
from shared.mediator import AuthorizationMetadata, Query, query_handler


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
