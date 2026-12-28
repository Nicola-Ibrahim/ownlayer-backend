import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

from hub.domain.infrastructure.aws_connection import AwsCustomerConnection
from hub.domain.infrastructure.terraform_run import (
    TerraformRun,
    TerraformRunStage,
    TerraformRunStatus,
)
from hub.domain.infrastructure.terraform_stack import AwsVpsStackConfiguration, TerraformStack
from worker.application.interfaces.infrastructure import (
    TerraformExecution,
    TerraformExecutionCandidate,
    TerraformPlanArtifact,
)
from worker.application.provisioning.process_terraform import ProcessTerraformRunHandler

NOW = datetime(2026, 12, 20, tzinfo=UTC)


def _candidate() -> TerraformExecutionCandidate:
    connection = AwsCustomerConnection.register(
        connection_id=uuid4(),
        organization_id=uuid4(),
        role_arn="arn:aws:iam::123456789012:role/DevelopersHub",
        external_id="integration-test-terraform-role-external-id",
        region="us-east-1",
        state_bucket="customer-terraform-state",
        state_key_prefix=f"unit/{uuid4()}",
        now=NOW,
    ).verify(account_id="123456789012", now=NOW)
    stack = TerraformStack.create(
        stack_id=uuid4(),
        organization_id=connection.organization_id,
        connection=connection,
        name="unit-stack",
        configuration=AwsVpsStackConfiguration(
            ssh_public_key="ssh-ed25519 " + "A" * 48,
            management_cidr="1.1.1.1/32",
        ),
        now=NOW,
    )
    run = TerraformRun.request_plan(run_id=uuid4(), stack=stack, now=NOW)
    return TerraformExecutionCandidate(run, stack, connection, NOW)


class Execution(TerraformExecution):
    def __init__(self, candidate: TerraformExecutionCandidate) -> None:
        self.candidate = candidate
        self.messages = []

    async def current_time(self):
        return NOW

    async def load(self, run_id):
        if self.candidate.run.id != run_id:
            return None
        return self.candidate

    async def recoverable_ids(self, *, now, limit):
        return (self.candidate.run.id,)

    async def persist(
        self,
        *,
        expected,
        run,
        expected_stack_version,
        expected_connection_version=None,
        stack=None,
        message=None,
        available_at=None,
    ):
        current = self.candidate
        if current.run != expected or current.stack.version != expected_stack_version:
            return False
        if (
            expected_connection_version is not None
            and current.connection.version != expected_connection_version
        ):
            return False
        self.candidate = TerraformExecutionCandidate(
            run,
            stack if stack is not None else current.stack,
            current.connection,
            NOW,
        )
        if message is not None:
            self.messages.append((message, available_at))
        return True


class Executor:
    async def plan(self, _connection, _stack, _run):
        return TerraformPlanArtifact(
            storage_key="unit/terraform.tfplan",
            digest="a" * 64,
            summary=("create aws_vpc.customer",),
        )

    async def apply(self, _connection, _stack, _run):
        return {"vpc_id": "vpc-12345678"}


class ConnectionChangingExecutor(Executor):
    def __init__(self, execution: Execution) -> None:
        self.execution = execution

    def _change_connection(self) -> None:
        current = self.execution.candidate
        assert current.connection is not None
        self.execution.candidate = TerraformExecutionCandidate(
            current.run,
            current.stack,
            replace(current.connection, version=current.connection.version + 1),
            NOW,
        )

    async def plan(self, _connection, _stack, _run):
        self._change_connection()
        return TerraformPlanArtifact(
            storage_key="unit/terraform.tfplan",
            digest="a" * 64,
            summary=("create aws_vpc.customer",),
        )

    async def apply(self, _connection, _stack, _run):
        self._change_connection()
        return {"vpc_id": "vpc-12345678"}


def test_terraform_plan_and_approved_apply_are_application_orchestrated() -> None:
    async def run() -> None:
        execution = Execution(_candidate())
        handler = ProcessTerraformRunHandler(execution, Executor())
        run_id = execution.candidate.run.id

        await handler.execute(run_id, TerraformRunStage.PLAN)

        assert execution.candidate.run.status is TerraformRunStatus.PLANNED
        approved = execution.candidate.run.approve(
            actor_id=uuid4(),
            expected_digest="a" * 64,
            now=NOW,
        )
        execution.candidate = TerraformExecutionCandidate(
            approved,
            execution.candidate.stack,
            execution.candidate.connection,
            NOW,
        )

        await handler.execute(run_id, TerraformRunStage.APPLY)

        assert execution.candidate.run.status is TerraformRunStatus.SUCCEEDED
        assert execution.candidate.run.outputs == {"vpc_id": "vpc-12345678"}
        assert execution.candidate.stack.active_run_id is None
        assert execution.candidate.stack.status.value != "applying"

    asyncio.run(run())


def test_terraform_result_is_rejected_if_connection_changes_during_provider_call() -> None:
    async def run() -> None:
        execution = Execution(_candidate())
        handler = ProcessTerraformRunHandler(execution, ConnectionChangingExecutor(execution))

        await handler.execute(execution.candidate.run.id, TerraformRunStage.PLAN)

        assert execution.candidate.run.status is TerraformRunStatus.FAILED
        assert execution.candidate.run.error_code == "execution_state_changed"
        assert execution.candidate.run.plan_digest is None

    asyncio.run(run())


def test_terraform_apply_connection_change_fails_run_and_releases_stack() -> None:
    async def run() -> None:
        execution = Execution(_candidate())
        run_id = execution.candidate.run.id
        await ProcessTerraformRunHandler(execution, Executor()).execute(
            run_id, TerraformRunStage.PLAN
        )
        current = execution.candidate
        approved = current.run.approve(
            actor_id=uuid4(),
            expected_digest="a" * 64,
            now=NOW,
        )
        execution.candidate = TerraformExecutionCandidate(
            approved,
            current.stack,
            current.connection,
            NOW,
        )

        handler = ProcessTerraformRunHandler(execution, ConnectionChangingExecutor(execution))
        await handler.execute(run_id, TerraformRunStage.APPLY)

        assert execution.candidate.run.status is TerraformRunStatus.FAILED
        assert execution.candidate.run.error_code == "execution_state_changed"
        assert execution.candidate.stack.active_run_id is None
        assert execution.candidate.stack.status.value == "failed"

    asyncio.run(run())
