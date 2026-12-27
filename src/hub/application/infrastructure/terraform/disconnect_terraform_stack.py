"""Stop Hub management of a customer-owned Terraform stack."""

from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from hub.application.infrastructure.terraform.create_terraform_stack import (
    TerraformStackResult,
    terraform_stack_result,
)
from hub.application.interfaces.infrastructure import (
    TerraformRunRepository,
    TerraformStackRepository,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import DomainError
from hub.domain.infrastructure.terraform_run import (
    TerraformRunStatus,
)
from shared.mediator import AuthorizationMetadata, Command, command_handler


class DisconnectTerraformStackCommand(BaseModel, Command[TerraformStackResult]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="infrastructure.terraform.disconnect", resource="terraform_stack"
    )

    organization_id: UUID
    stack_id: UUID


@command_handler(DisconnectTerraformStackCommand)
class DisconnectTerraformStackHandler:
    def __init__(self, stacks: TerraformStackRepository, runs: TerraformRunRepository) -> None:
        self._stacks = stacks
        self._runs = runs

    async def execute(self, command: DisconnectTerraformStackCommand) -> TerraformStackResult:
        stack = await self._stacks.get_for_update(
            organization_id=command.organization_id,
            stack_id=command.stack_id,
        )
        if stack is None:
            raise HubApplicationError(
                "not_found", "Terraform stack was not found", kind="not_found"
            )
        now: datetime = await self._stacks.current_time()
        active_run = await self._runs.get_active_for_stack(
            organization_id=stack.organization_id,
            stack_id=stack.id,
        )
        if active_run is not None:
            if active_run.status in {TerraformRunStatus.RUNNING, TerraformRunStatus.APPLYING}:
                raise HubApplicationError(
                    "terraform_run_in_progress",
                    "Wait for the current Terraform provider operation before disconnecting",
                    kind="conflict",
                )
            try:
                await self._runs.save(active_run.stale(now=now))
            except DomainError as error:
                raise HubApplicationError(
                    "terraform_run_in_progress",
                    "Wait for the current Terraform provider operation before disconnecting",
                    kind="conflict",
                ) from error
        try:
            disconnected = stack.disconnect(now=now)
        except DomainError as error:
            raise HubApplicationError(
                "terraform_run_in_progress",
                "Wait for the current Terraform provider operation before disconnecting",
                kind="conflict",
            ) from error
        if disconnected is not stack and not await self._stacks.save(
            disconnected, expected_version=stack.version
        ):
            raise HubApplicationError(
                "terraform_stack_changed",
                "Terraform stack changed while disconnecting Hub management",
                kind="conflict",
            )
        return terraform_stack_result(disconnected)
