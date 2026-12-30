import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from pydantic import SecretStr

from ownlayer_contracts.infrastructure import (
    TerraformExecutionCommand,
    TerraformExecutionConfiguration,
    TerraformExecutionContext,
)
from worker.jobs.servers.contracts import InfrastructureClaim
from worker.jobs.terraform.contracts import TerraformExecutorError, TerraformPlanArtifact
from worker.jobs.terraform.execute import ExecuteTerraformJob

NOW = datetime(2026, 12, 20, tzinfo=UTC)


def command(stage: str = "plan") -> TerraformExecutionCommand:
    return TerraformExecutionCommand(
        run_id=uuid4(),
        generation=4,
        stage=stage,
        stack_revision=3,
        expected_stack_version=12,
        deadline_at=NOW + timedelta(hours=2),
    )


def context(value: TerraformExecutionCommand) -> TerraformExecutionContext:
    return TerraformExecutionContext(
        run_id=value.run_id,
        generation=value.generation,
        stage=value.stage,
        organization_id=uuid4(),
        stack_id=uuid4(),
        connection_id=uuid4(),
        stack_revision=value.stack_revision,
        stack_version=value.expected_stack_version,
        connection_version=9,
        role_arn="arn:aws:iam::123456789012:role/DevelopersHub",
        external_id=SecretStr("integration-test-terraform-role-external-id"),
        region="us-east-1",
        state_bucket="customer-terraform-state",
        state_key_prefix=f"unit/{uuid4()}",
        stack_name="unit-stack",
        blueprint="aws-fastapi-vps-postgresql",
        blueprint_version="1.0.0",
        configuration=TerraformExecutionConfiguration(
            ssh_public_key="ssh-ed25519 " + "A" * 48,
            management_cidr="1.1.1.1/32",
            network_cidr="10.240.0.0/16",
            instance_type="t3.medium",
            database_storage_gib=100,
        ),
        plan_digest="a" * 64 if value.stage == "apply" else None,
        plan_storage_key="unit/terraform.tfplan" if value.stage == "apply" else None,
        approved=value.stage == "apply",
    )


class Execution:
    def __init__(self, *, finish_result: bool = True) -> None:
        self.finish_result = finish_result
        self.accepted = []
        self.finished: list[tuple[str, dict[str, object] | None, str | None]] = []

    async def accept(self, task, connection_version):
        self.accepted.append((task, connection_version))
        return True

    async def claim(self, task):
        return InfrastructureClaim(
            operation_id=task.run_id,
            generation=task.generation,
            expected_version=9,
            attempt=1,
            stage=task.stage,
            deadline_at=task.deadline_at,
            claim_token=uuid4(),
            claim_expires_at=NOW + timedelta(minutes=100),
        )

    async def finish(self, claim, *, outcome, result=None, error_code=None):
        self.finished.append((outcome, result, error_code))
        return self.finish_result

    async def recover_due(self, *, limit=100):
        return 0


class ContextReader:
    async def get(self, task):
        return context(task)


class Executor:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.plan_calls = 0

    async def plan(self, _connection, _stack, _run):
        self.plan_calls += 1
        if self.fail:
            raise TerraformExecutorError("provider_unavailable")
        return TerraformPlanArtifact(
            storage_key="unit/terraform.tfplan",
            digest="a" * 64,
            summary=("create aws_vpc.customer",),
        )

    async def apply(self, _connection, _stack, _run):
        if self.fail:
            raise TerraformExecutorError("provider_unavailable")
        return {"vpc_id": "vpc-12345678"}


def test_terraform_plan_persists_provider_observation_to_worker_execution() -> None:
    async def run() -> None:
        task = command()
        execution = Execution()
        result = await ExecuteTerraformJob(execution, ContextReader(), Executor()).execute(task)

        assert result.outcome == "succeeded"
        assert execution.accepted[0][1] == 9
        assert execution.finished == [
            (
                "succeeded",
                {
                    "plan_digest": "a" * 64,
                    "plan_storage_key": "unit/terraform.tfplan",
                    "plan_summary": ("create aws_vpc.customer",),
                },
                None,
            )
        ]

    asyncio.run(run())


def test_approved_apply_reports_outputs_and_exact_approved_plan_digest() -> None:
    async def run() -> None:
        task = command("apply")
        execution = Execution()
        result = await ExecuteTerraformJob(execution, ContextReader(), Executor()).execute(task)

        assert result.outcome == "succeeded"
        assert execution.finished == [
            ("succeeded", {"plan_digest": "a" * 64, "outputs": {"vpc_id": "vpc-12345678"}}, None)
        ]

    asyncio.run(run())


def test_provider_failure_is_reported_as_a_typed_technical_outcome() -> None:
    async def run() -> None:
        execution = Execution()
        result = await ExecuteTerraformJob(execution, ContextReader(), Executor(fail=True)).execute(
            command()
        )

        assert result.outcome == "failed"
        assert execution.finished == [("failed", None, "provider_unavailable")]

    asyncio.run(run())


def test_expired_worker_claim_cannot_report_successful_apply() -> None:
    async def run() -> None:
        execution = Execution(finish_result=False)
        result = await ExecuteTerraformJob(execution, ContextReader(), Executor()).execute(
            command("apply")
        )

        assert result.outcome == "ignored"
        assert execution.finished[0][0] == "succeeded"

    asyncio.run(run())


def test_duplicate_terraform_delivery_does_not_repeat_completed_plan() -> None:
    class DuplicateExecution(Execution):
        async def accept(self, task, connection_version):
            self.accepted.append((task, connection_version))
            return False

        async def claim(self, _task):
            return None

    async def run() -> None:
        execution = DuplicateExecution()
        executor = Executor()
        result = await ExecuteTerraformJob(execution, ContextReader(), executor).execute(command())

        assert result.accepted is False
        assert result.outcome == "ignored"
        assert executor.plan_calls == 0
        assert execution.finished == []

    asyncio.run(run())
