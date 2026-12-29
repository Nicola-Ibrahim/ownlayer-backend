"""TaskIQ registrations for isolated customer infrastructure execution."""

from uuid import UUID

from dishka.integrations.taskiq import FromDishka, inject

from hub.domain.infrastructure.terraform_run import (
    TerraformRunStage,
)
from hub.messages.infrastructure import (
    SERVER_CONFIGURE_TOPIC,
    SERVER_VERIFY_TOPIC,
    SERVER_VERIFY_V2_TOPIC,
    TERRAFORM_APPLY_TOPIC,
    TERRAFORM_PLAN_TOPIC,
    ServerVerificationCommand,
)
from worker.brokers import infrastructure_broker as broker
from worker.jobs.servers.configure import (
    ConfigureServerJob,
)
from worker.jobs.servers.recover_verifications import RecoverServerVerificationsJob
from worker.jobs.servers.verify import (
    VerifyServerJob,
)
from worker.jobs.servers.verify_legacy import VerifyServerJob as LegacyVerifyServerJob
from worker.jobs.terraform.execute import ExecuteTerraformJob

SERVER_VERIFICATION_RECOVERY_TASK = "server.verify.recover.v1"
SERVER_VERIFICATION_V2_RECOVERY_TASK = "server.verify.recover.v2"
SERVER_CONFIGURATION_RECOVERY_TASK = "server.configure.recover.v1"
TERRAFORM_RUN_RECOVERY_TASK = "terraform.recover.v1"


@broker.task(task_name=SERVER_VERIFY_TOPIC)
@inject(patch_module=True)
async def verify_customer_server(
    operation_id: str,
    handler: FromDishka[LegacyVerifyServerJob | None],
) -> None:
    if handler is None:
        raise RuntimeError("Customer server verification is not configured")
    await handler.execute(UUID(operation_id))


@broker.task(
    task_name=SERVER_VERIFICATION_RECOVERY_TASK,
    schedule=[{"interval": 30}],
)
@inject(patch_module=True)
async def recover_customer_server_verifications(
    handler: FromDishka[LegacyVerifyServerJob | None],
) -> None:
    if handler is not None:
        await handler.recover_due()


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
    from datetime import datetime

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
    handler: FromDishka[ConfigureServerJob | None],
) -> None:
    if handler is None:
        raise RuntimeError("Customer server configuration is not configured")
    await handler.execute(UUID(operation_id))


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
    handler: FromDishka[ExecuteTerraformJob | None],
) -> None:
    if handler is None:
        raise RuntimeError("Customer Terraform execution is disabled or unavailable")
    await handler.execute(UUID(run_id), TerraformRunStage.PLAN)


@broker.task(task_name=TERRAFORM_APPLY_TOPIC)
@inject(patch_module=True)
async def apply_customer_terraform_stack(
    run_id: str,
    handler: FromDishka[ExecuteTerraformJob | None],
) -> None:
    if handler is None:
        raise RuntimeError("Customer Terraform execution is disabled or unavailable")
    await handler.execute(UUID(run_id), TerraformRunStage.APPLY)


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
