"""Apply one fenced Worker Terraform plan observation."""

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
from ownlayer_contracts.infrastructure import TerraformExecutionResultMessage


class CompleteTerraformPlanResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    applied: bool
    duplicate: bool


class CompleteTerraformPlanCommand(BaseModel, Command[CompleteTerraformPlanResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="infrastructure.terraform.plan.result", mode="internal"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    message: TerraformExecutionResultMessage


@command_handler(CompleteTerraformPlanCommand)
class CompleteTerraformPlanHandler:
    def __init__(
        self,
        connections: AwsCustomerConnectionRepository,
        stacks: TerraformStackRepository,
        runs: TerraformRunRepository,
    ) -> None:
        self._connections = connections
        self._stacks = stacks
        self._runs = runs

    async def execute(self, command: CompleteTerraformPlanCommand) -> CompleteTerraformPlanResult:
        message = command.message
        if message.stage != "plan":
            raise HubApplicationError(
                "terraform_result_invalid", "Terraform result stage is invalid", kind="invalid"
            )
        run = await self._runs.get_for_update(message.run_id)
        if (
            run is None
            or run.dispatch_generation != message.generation
            or run.stack_revision != message.stack_revision
        ):
            return CompleteTerraformPlanResult(applied=False, duplicate=False)
        now = datetime.now(UTC)
        if message.occurred_at < run.created_at:
            raise HubApplicationError(
                "terraform_result_invalid",
                "Terraform plan result timestamp is invalid",
                kind="invalid",
            )
        if message.occurred_at > run.deadline_at:
            return CompleteTerraformPlanResult(applied=False, duplicate=False)
        if (message.occurred_at - now).total_seconds() > 120:
            raise HubApplicationError(
                "terraform_result_invalid", "Terraform result timestamp is invalid", kind="invalid"
            )
        if run.status in {
            TerraformRunStatus.PLANNED,
            TerraformRunStatus.APPROVED,
            TerraformRunStatus.SUCCEEDED,
            TerraformRunStatus.FAILED,
            TerraformRunStatus.STALE,
        }:
            return CompleteTerraformPlanResult(
                applied=False,
                duplicate=(
                    (
                        message.outcome == "succeeded"
                        and run.plan_digest == message.plan_digest
                        and run.status
                        in {
                            TerraformRunStatus.PLANNED,
                            TerraformRunStatus.APPROVED,
                            TerraformRunStatus.SUCCEEDED,
                        }
                    )
                    or (
                        message.outcome == "failed"
                        and run.status is TerraformRunStatus.FAILED
                        and run.error_code == message.error_code
                    )
                ),
            )
        stack = await self._stacks.get_for_update(
            organization_id=run.organization_id, stack_id=run.stack_id
        )
        if (
            stack is None
            or stack.revision != message.stack_revision
            or stack.version != message.stack_version
        ):
            return CompleteTerraformPlanResult(applied=False, duplicate=False)
        connection = await self._connections.get_for_update(
            organization_id=stack.organization_id, connection_id=stack.connection_id
        )
        if (
            connection is None
            or connection.version != message.connection_version
            or connection.status is not AwsConnectionStatus.VERIFIED
        ):
            return CompleteTerraformPlanResult(applied=False, duplicate=False)
        try:
            if message.outcome == "failed":
                if message.error_code is None:
                    raise DomainError("Terraform failure error code is missing.")
                updated = run.apply_worker_failure(
                    generation=message.generation,
                    stack_revision=message.stack_revision,
                    stage=TerraformRunStage.PLAN,
                    attempt=message.attempt,
                    error_code=message.error_code,
                    now=now,
                )
            else:
                if (
                    message.plan_digest is None
                    or message.plan_storage_key is None
                    or message.plan_summary is None
                ):
                    raise DomainError("Terraform plan observations are incomplete.")
                updated = run.apply_worker_plan_result(
                    generation=message.generation,
                    stack_revision=message.stack_revision,
                    connection_version=message.connection_version,
                    attempt=message.attempt,
                    plan_digest=message.plan_digest,
                    plan_storage_key=message.plan_storage_key,
                    summary=message.plan_summary,
                    now=now,
                )
        except DomainError as error:
            raise HubApplicationError(
                "terraform_result_invalid", "Terraform plan result is invalid", kind="conflict"
            ) from error
        await self._runs.save(updated)
        return CompleteTerraformPlanResult(applied=True, duplicate=False)
