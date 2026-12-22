"""TaskIQ registrations for isolated customer infrastructure execution."""

from uuid import UUID

from dishka.integrations.taskiq import FromDishka, inject

from hub.application.infrastructure.servers.process_configuration import (
    ProcessServerConfigurationHandler,
)
from hub.application.infrastructure.servers.process_verification import (
    ProcessServerVerificationHandler,
)
from hub.application.infrastructure.terraform.process import ProcessTerraformRunHandler
from hub.application.messages.infrastructure import (
    CUSTOMER_TERRAFORM_APPLY,
    CUSTOMER_TERRAFORM_PLAN,
    CUSTOMER_VPS_CONFIGURATION,
    CUSTOMER_VPS_VERIFICATION,
    SERVER_CONFIGURATION_RECOVERY,
    SERVER_VERIFICATION_RECOVERY,
    TERRAFORM_RUN_RECOVERY,
)
from hub.domain.infrastructure.terraform_run import (
    TerraformRunStage,
)
from worker.brokers import infrastructure_broker as broker


@broker.task(task_name=CUSTOMER_VPS_VERIFICATION)
@inject(patch_module=True)
async def verify_customer_server(
    operation_id: str,
    handler: FromDishka[ProcessServerVerificationHandler | None],
) -> None:
    if handler is None:
        raise RuntimeError("Customer server verification is not configured")
    await handler.execute(UUID(operation_id))


@broker.task(
    task_name=SERVER_VERIFICATION_RECOVERY,
    schedule=[{"interval": 30}],
)
@inject(patch_module=True)
async def recover_customer_server_verifications(
    handler: FromDishka[ProcessServerVerificationHandler | None],
) -> None:
    if handler is not None:
        await handler.recover_due()


@broker.task(task_name=CUSTOMER_VPS_CONFIGURATION)
@inject(patch_module=True)
async def configure_customer_server_runtime(
    operation_id: str,
    handler: FromDishka[ProcessServerConfigurationHandler | None],
) -> None:
    if handler is None:
        raise RuntimeError("Customer server configuration is not configured")
    await handler.execute(UUID(operation_id))


@broker.task(
    task_name=SERVER_CONFIGURATION_RECOVERY,
    schedule=[{"interval": 30}],
)
@inject(patch_module=True)
async def recover_customer_server_configurations(
    handler: FromDishka[ProcessServerConfigurationHandler | None],
) -> None:
    if handler is not None:
        await handler.recover_due()


@broker.task(task_name=CUSTOMER_TERRAFORM_PLAN)
@inject(patch_module=True)
async def plan_customer_terraform_stack(
    run_id: str,
    handler: FromDishka[ProcessTerraformRunHandler | None],
) -> None:
    if handler is None:
        raise RuntimeError("Customer Terraform execution is disabled or unavailable")
    await handler.execute(UUID(run_id), TerraformRunStage.PLAN)


@broker.task(task_name=CUSTOMER_TERRAFORM_APPLY)
@inject(patch_module=True)
async def apply_customer_terraform_stack(
    run_id: str,
    handler: FromDishka[ProcessTerraformRunHandler | None],
) -> None:
    if handler is None:
        raise RuntimeError("Customer Terraform execution is disabled or unavailable")
    await handler.execute(UUID(run_id), TerraformRunStage.APPLY)


@broker.task(
    task_name=TERRAFORM_RUN_RECOVERY,
    schedule=[{"interval": 30}],
)
@inject(patch_module=True)
async def recover_customer_terraform_runs(
    handler: FromDishka[ProcessTerraformRunHandler | None],
) -> None:
    if handler is not None:
        await handler.recover_due()
