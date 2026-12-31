"""Apply one fenced Worker Terraform apply observation."""

from datetime import UTC, datetime
from typing import ClassVar

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.infrastructure import (
    AwsCustomerConnectionRepository,
    TerraformRunRepository,
    TerraformStackRepository,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import DomainError
from hub.domain.infrastructure.aws_connection import AwsConnectionStatus
from hub.domain.infrastructure.terraform_run import TerraformRunStage, TerraformRunStatus
from hub.domain.infrastructure.terraform_stack import TerraformStackStatus
from ownlayer_contracts.infrastructure import TerraformExecutionResultMessage


class CompleteTerraformApplyResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    applied: bool
    duplicate: bool


class CompleteTerraformApplyCommand(BaseModel, Command[CompleteTerraformApplyResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="infrastructure.terraform.apply.result", mode="internal"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    message: TerraformExecutionResultMessage


@command_handler(CompleteTerraformApplyCommand)
class CompleteTerraformApplyHandler:
    def __init__(
        self,
        connections: AwsCustomerConnectionRepository,
        stacks: TerraformStackRepository,
        runs: TerraformRunRepository,
    ) -> None:
        self._connections = connections
        self._stacks = stacks
        self._runs = runs

    async def execute(self, command: CompleteTerraformApplyCommand) -> CompleteTerraformApplyResult:
        message = command.message
        if message.stage != "apply":
            raise HubApplicationError(
                "terraform_result_invalid", "Terraform result stage is invalid", kind="invalid"
            )
        run = await self._runs.get_for_update(message.run_id)
        if (
            run is None
            or run.dispatch_generation != message.generation
            or run.stack_revision != message.stack_revision
        ):
            return CompleteTerraformApplyResult(applied=False, duplicate=False)
        if run.status in {
            TerraformRunStatus.SUCCEEDED,
            TerraformRunStatus.FAILED,
            TerraformRunStatus.STALE,
        }:
            return CompleteTerraformApplyResult(
                applied=False,
                duplicate=(
                    message.outcome == "succeeded"
                    and run.status is TerraformRunStatus.SUCCEEDED
                    and run.outputs == message.outputs
                    or message.outcome == "failed"
                    and run.status is TerraformRunStatus.FAILED
                    and run.error_code == message.error_code
                ),
            )
        stack = await self._stacks.get_for_update(
            organization_id=run.organization_id, stack_id=run.stack_id
        )
        if (
            stack is None
            or stack.revision != message.stack_revision
            or stack.version != message.stack_version
            or stack.active_run_id != run.id
            or stack.status is not TerraformStackStatus.APPLYING
        ):
            return CompleteTerraformApplyResult(applied=False, duplicate=False)
        connection = await self._connections.get_for_update(
            organization_id=stack.organization_id, connection_id=stack.connection_id
        )
        if (
            connection is None
            or connection.version != message.connection_version
            or connection.status is not AwsConnectionStatus.VERIFIED
        ):
            return CompleteTerraformApplyResult(applied=False, duplicate=False)
        now = datetime.now(UTC)
        if message.occurred_at < run.created_at:
            raise HubApplicationError(
                "terraform_result_invalid",
                "Terraform apply result timestamp is invalid",
                kind="invalid",
            )
        if message.occurred_at > run.deadline_at:
            return CompleteTerraformApplyResult(applied=False, duplicate=False)
        if (message.occurred_at - now).total_seconds() > 120:
            raise HubApplicationError(
                "terraform_result_invalid", "Terraform result timestamp is invalid", kind="invalid"
            )
        try:
            if message.outcome == "failed":
                if message.error_code is None:
                    raise DomainError("Terraform failure error code is missing.")
                updated = run.apply_worker_failure(
                    generation=message.generation,
                    stack_revision=message.stack_revision,
                    stage=TerraformRunStage.APPLY,
                    attempt=message.attempt,
                    error_code=message.error_code,
                    now=now,
                )
                completed_stack = stack.finish_apply(run_id=run.id, succeeded=False, now=now)
            else:
                if message.plan_digest is None or message.outputs is None:
                    raise DomainError("Terraform apply observations are incomplete.")
                updated = run.apply_worker_apply_result(
                    generation=message.generation,
                    stack_revision=message.stack_revision,
                    connection_version=message.connection_version,
                    attempt=message.attempt,
                    expected_digest=message.plan_digest,
                    outputs=message.outputs,
                    now=now,
                )
                completed_stack = stack.finish_apply(run_id=run.id, succeeded=True, now=now)
        except DomainError as error:
            raise HubApplicationError(
                "terraform_result_invalid", "Terraform apply result is invalid", kind="conflict"
            ) from error
        await self._runs.save(updated)
        if not await self._stacks.save(completed_stack, expected_version=stack.version):
            raise HubApplicationError(
                "terraform_stack_changed", "Terraform stack changed while applying", kind="conflict"
            )
        return CompleteTerraformApplyResult(applied=True, duplicate=False)
