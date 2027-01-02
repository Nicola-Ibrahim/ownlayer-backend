"""Approve the exact Terraform plan shown to the customer and enqueue its apply."""

from datetime import UTC, datetime
from typing import ClassVar, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.infrastructure.terraform.request_terraform_plan import (
    TerraformRunResult,
    terraform_run_result,
)
from hub.application.interfaces.infrastructure import (
    AwsCustomerConnectionRepository,
    TerraformRunRepository,
    TerraformStackRepository,
)
from hub.application.interfaces.outbox import TransactionalOutbox
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import DomainError
from hub.domain.infrastructure.terraform_run import (
    TerraformRunStatus,
)
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from ownlayer_contracts.infrastructure import (
    apply_customer_terraform,
)


class ApproveTerraformPlanCommand(BaseModel, Command[TerraformRunResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="infrastructure.terraform.approve", resource="terraform_stack"
    )

    organization_id: UUID
    stack_id: UUID
    run_id: UUID
    plan_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    acknowledge_customer_cloud_costs: Literal[True]


@command_handler(ApproveTerraformPlanCommand)
class ApproveTerraformPlanHandler:
    def __init__(
        self,
        connections: AwsCustomerConnectionRepository,
        stacks: TerraformStackRepository,
        runs: TerraformRunRepository,
        outbox: TransactionalOutbox,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self._connections = connections
        self._stacks = stacks
        self._runs = runs
        self._outbox = outbox
        self._principal = principal

    async def execute(self, command: ApproveTerraformPlanCommand) -> TerraformRunResult:
        stack = await self._stacks.get_for_update(
            organization_id=command.organization_id,
            stack_id=command.stack_id,
        )
        if stack is None:
            raise HubApplicationError(
                "not_found", "Terraform stack was not found", kind="not_found"
            )
        connection = await self._connections.get_for_update(
            organization_id=stack.organization_id,
            connection_id=stack.connection_id,
        )
        if connection is None:
            raise HubApplicationError("not_found", "AWS connection was not found", kind="not_found")
        stack.require_connection(connection)
        run = await self._runs.get_for_update(command.run_id)
        if run is None or run.organization_id != stack.organization_id or run.stack_id != stack.id:
            raise HubApplicationError("not_found", "Terraform run was not found", kind="not_found")
        if run.stack_revision != stack.revision:
            raise HubApplicationError(
                "terraform_plan_stale",
                "Terraform plan no longer matches the stack",
                kind="conflict",
            )
        now = datetime.now(UTC)
        try:
            approved = run.approve(
                actor_id=self._principal.user_id,
                expected_digest=command.plan_digest,
                now=now,
            )
        except DomainError as error:
            raise HubApplicationError(
                "terraform_plan_unavailable",
                "Terraform plan is no longer available for approval",
                kind="conflict",
            ) from error
        expected_stack_version = stack.version
        if stack.active_run_id is None:
            try:
                applying_stack = stack.begin_apply(
                    run_id=approved.id, connection=connection, now=now
                )
            except DomainError as error:
                raise HubApplicationError(
                    "terraform_stack_unavailable",
                    "Terraform stack cannot begin its approved apply",
                    kind="conflict",
                ) from error
            if not await self._stacks.save(applying_stack, expected_version=stack.version):
                raise HubApplicationError(
                    "terraform_stack_changed",
                    "Terraform stack changed while approving the plan",
                    kind="conflict",
                )
            expected_stack_version = applying_stack.version
        elif stack.active_run_id != approved.id:
            raise HubApplicationError(
                "terraform_stack_busy", "Terraform stack has another active run", kind="conflict"
            )
        await self._runs.save(approved)
        if approved.status is TerraformRunStatus.APPROVED:
            await self._outbox.schedule(
                apply_customer_terraform(
                    approved.id,
                    approved.dispatch_generation,
                    approved.stack_revision,
                    expected_stack_version,
                    approved.deadline_at,
                ),
                available_at=now,
            )
        return terraform_run_result(approved)
