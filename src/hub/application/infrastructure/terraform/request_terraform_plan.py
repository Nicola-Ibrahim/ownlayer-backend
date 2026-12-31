"""Persist and enqueue a customer-visible Terraform plan request."""

from datetime import UTC, datetime
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.infrastructure import (
    AwsCustomerConnectionRepository,
    TerraformRunRepository,
    TerraformStackRepository,
)
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import DomainError
from hub.domain.infrastructure.terraform_run import (
    TerraformRun,
    TerraformRunStatus,
)
from ownlayer_contracts.infrastructure import (
    plan_customer_terraform,
)


class TerraformRunResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    run_id: UUID
    organization_id: UUID
    stack_id: UUID
    stack_revision: int
    status: TerraformRunStatus
    attempts: int
    created_at: datetime
    updated_at: datetime
    deadline_at: datetime
    plan_digest: str | None
    plan_summary: tuple[str, ...] | None
    approved_by: UUID | None
    approved_at: datetime | None
    outputs: dict[str, str] | None
    completed_at: datetime | None
    error_code: str | None


class RequestTerraformPlanCommand(BaseModel, Command[TerraformRunResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="infrastructure.terraform.plan", resource="terraform_stack"
    )

    organization_id: UUID
    stack_id: UUID


@command_handler(RequestTerraformPlanCommand)
class RequestTerraformPlanHandler:
    def __init__(
        self,
        connections: AwsCustomerConnectionRepository,
        stacks: TerraformStackRepository,
        runs: TerraformRunRepository,
        outbox: TransactionalOutbox,
    ) -> None:
        self._connections = connections
        self._stacks = stacks
        self._runs = runs
        self._outbox = outbox

    async def execute(self, command: RequestTerraformPlanCommand) -> TerraformRunResult:
        stack = await self._stacks.get_for_update(
            organization_id=command.organization_id,
            stack_id=command.stack_id,
        )
        if stack is None:
            raise HubApplicationError(
                "not_found", "Terraform stack was not found", kind="not_found"
            )
        active = await self._runs.get_active_for_stack(
            organization_id=stack.organization_id,
            stack_id=stack.id,
        )
        if active is not None:
            if active.status is TerraformRunStatus.PENDING:
                await self._outbox.schedule(
                    plan_customer_terraform(
                        active.id,
                        active.dispatch_generation,
                        active.stack_revision,
                        stack.version,
                        active.deadline_at,
                    ),
                    available_at=active.created_at,
                )
            return terraform_run_result(active)
        connection = await self._connections.get_for_update(
            organization_id=stack.organization_id,
            connection_id=stack.connection_id,
        )
        if connection is None:
            raise HubApplicationError("not_found", "AWS connection was not found", kind="not_found")
        stack.require_connection(connection)
        now = datetime.now(UTC)
        try:
            run = TerraformRun.request_plan(run_id=uuid4(), stack=stack, now=now)
        except DomainError as error:
            raise HubApplicationError(
                "terraform_stack_unavailable",
                "Terraform stack cannot be planned in its current state",
                kind="conflict",
            ) from error
        if not await self._runs.add(run):
            active = await self._runs.get_active_for_stack(
                organization_id=stack.organization_id,
                stack_id=stack.id,
            )
            if active is None:
                raise HubApplicationError(
                    "terraform_plan_conflict",
                    "Terraform plan could not be scheduled",
                    kind="conflict",
                )
            return terraform_run_result(active)
        await self._outbox.schedule(
            plan_customer_terraform(
                run.id,
                run.dispatch_generation,
                run.stack_revision,
                stack.version,
                run.deadline_at,
            ),
            available_at=run.created_at,
        )
        return terraform_run_result(run)


def terraform_run_result(run: TerraformRun) -> TerraformRunResult:
    return TerraformRunResult(
        run_id=run.id,
        organization_id=run.organization_id,
        stack_id=run.stack_id,
        stack_revision=run.stack_revision,
        status=run.status,
        attempts=run.attempts,
        created_at=run.created_at,
        updated_at=run.updated_at,
        deadline_at=run.deadline_at,
        plan_digest=run.plan_digest,
        plan_summary=run.plan_summary,
        approved_by=run.approved_by,
        approved_at=run.approved_at,
        outputs=run.outputs,
        completed_at=run.completed_at,
        error_code=run.error_code,
    )
