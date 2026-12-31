"""TaskIQ registrations for isolated customer infrastructure execution."""

from datetime import datetime
from uuid import UUID

from dishka.integrations.taskiq import FromDishka, inject

from ownlayer_contracts.infrastructure import (
    SERVER_CONFIGURE_TOPIC,
    SERVER_VERIFY_V2_TOPIC,
    TERRAFORM_APPLY_TOPIC,
    TERRAFORM_PLAN_TOPIC,
    ServerConfigurationCommand,
    ServerVerificationCommand,
    TerraformExecutionCommand,
)
from worker.brokers import infrastructure_broker as broker
from worker.jobs.servers.configure import (
    ConfigureServerJob,
)
from worker.jobs.servers.recover_verifications import RecoverServerVerificationsJob
from worker.jobs.servers.verify import (
    VerifyServerJob,
)
from worker.jobs.terraform.execute import ExecuteTerraformJob

SERVER_VERIFICATION_V2_RECOVERY_TASK = "server.verify.recover.v2"
SERVER_CONFIGURATION_RECOVERY_TASK = "server.configure.recover.v1"
TERRAFORM_RUN_RECOVERY_TASK = "terraform.recover.v1"


@broker.task(task_name=SERVER_VERIFY_V2_TOPIC)
@inject(patch_module=True)
async def verify_customer_server_v2(
    operation_id: str,
    generation: int,
    expected_server_version: int,
    deadline_at: str,
    handler: FromDishka[VerifyServerJob | None],
) -> None:
    if handler is None:
        raise RuntimeError("Independent customer server verification is not configured")
    await handler.execute(
        ServerVerificationCommand(
            operation_id=UUID(operation_id),
            generation=generation,
            expected_server_version=expected_server_version,
            deadline_at=datetime.fromisoformat(deadline_at),
        )
    )


@broker.task(
    task_name=SERVER_VERIFICATION_V2_RECOVERY_TASK,
    schedule=[{"interval": 30}],
)
@inject(patch_module=True)
async def recover_customer_server_verifications_v2(
    handler: FromDishka[RecoverServerVerificationsJob | None],
) -> None:
    if handler is not None:
        await handler.execute()


@broker.task(task_name=SERVER_CONFIGURE_TOPIC)
@inject(patch_module=True)
async def configure_customer_server_runtime(
    operation_id: str,
    generation: int,
    expected_server_version: int,
    deadline_at: str,
    handler: FromDishka[ConfigureServerJob | None],
) -> None:
    if handler is None:
        raise RuntimeError("Customer server configuration is not configured")
    command = ServerConfigurationCommand(
        operation_id=UUID(operation_id),
        generation=generation,
        expected_server_version=expected_server_version,
        deadline_at=datetime.fromisoformat(deadline_at),
    )
    await handler.execute(command)


@broker.task(
    task_name=SERVER_CONFIGURATION_RECOVERY_TASK,
    schedule=[{"interval": 30}],
)
@inject(patch_module=True)
async def recover_customer_server_configurations(
    handler: FromDishka[ConfigureServerJob | None],
) -> None:
    if handler is not None:
        await handler.recover_due()


@broker.task(task_name=TERRAFORM_PLAN_TOPIC)
@inject(patch_module=True)
async def plan_customer_terraform_stack(
    run_id: str,
    generation: int,
    stage: str,
    stack_revision: int,
    expected_stack_version: int,
    deadline_at: str,
    handler: FromDishka[ExecuteTerraformJob | None],
) -> None:
    if handler is None:
        raise RuntimeError("Customer Terraform execution is disabled or unavailable")
    command = TerraformExecutionCommand(
        run_id=UUID(run_id),
        generation=generation,
        stage=stage,
        stack_revision=stack_revision,
        expected_stack_version=expected_stack_version,
        deadline_at=datetime.fromisoformat(deadline_at),
    )
    if command.stage != "plan":
        raise ValueError("Terraform plan task received an incompatible stage")
    await handler.execute(command)


@broker.task(task_name=TERRAFORM_APPLY_TOPIC)
@inject(patch_module=True)
async def apply_customer_terraform_stack(
    run_id: str,
    generation: int,
    stage: str,
    stack_revision: int,
    expected_stack_version: int,
    deadline_at: str,
    handler: FromDishka[ExecuteTerraformJob | None],
) -> None:
    if handler is None:
        raise RuntimeError("Customer Terraform execution is disabled or unavailable")
    command = TerraformExecutionCommand(
        run_id=UUID(run_id),
        generation=generation,
        stage=stage,
        stack_revision=stack_revision,
        expected_stack_version=expected_stack_version,
        deadline_at=datetime.fromisoformat(deadline_at),
    )
    if command.stage != "apply":
        raise ValueError("Terraform apply task received an incompatible stage")
    await handler.execute(command)


@broker.task(
    task_name=TERRAFORM_RUN_RECOVERY_TASK,
    schedule=[{"interval": 30}],
)
@inject(patch_module=True)
async def recover_customer_terraform_runs(
    handler: FromDishka[ExecuteTerraformJob | None],
) -> None:
    if handler is not None:
        await handler.recover_due()
