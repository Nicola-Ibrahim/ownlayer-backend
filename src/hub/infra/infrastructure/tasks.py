"""Task registrations for isolated customer infrastructure execution."""

from uuid import UUID

from dishka.integrations.taskiq import FromDishka, inject

from hub.domain.infrastructure.terraform_run import (
    TerraformRunStage,
)
from hub.infra.infrastructure.configuration_worker import CustomerVpsConfigurationProcessor
from hub.infra.infrastructure.taskiq_broker import broker
from hub.infra.infrastructure.terraform_worker import TerraformRunProcessor
from hub.infra.infrastructure.verification_worker import CustomerVpsVerificationProcessor
from hub.infra.task_topics import (
    CUSTOMER_TERRAFORM_APPLY,
    CUSTOMER_TERRAFORM_PLAN,
    CUSTOMER_VPS_CONFIGURATION,
    CUSTOMER_VPS_VERIFICATION,
)


@broker.task(task_name=CUSTOMER_VPS_VERIFICATION)
@inject(patch_module=True)
async def verify_customer_server(
    operation_id: str,
    processor: FromDishka[CustomerVpsVerificationProcessor | None],
) -> None:
    if processor is None:
        raise RuntimeError("Customer server verification is not configured")
    await processor.process(UUID(operation_id))


@broker.task(
    task_name="developers_hub.infrastructure.recover_server_verifications",
    schedule=[{"interval": 30}],
)
@inject(patch_module=True)
async def recover_customer_server_verifications(
    processor: FromDishka[CustomerVpsVerificationProcessor | None],
) -> None:
    if processor is not None:
        await processor.recover_due()


@broker.task(task_name=CUSTOMER_VPS_CONFIGURATION)
@inject(patch_module=True)
async def configure_customer_server_runtime(
    operation_id: str,
    processor: FromDishka[CustomerVpsConfigurationProcessor | None],
) -> None:
    if processor is None:
        raise RuntimeError("Customer server configuration is not configured")
    await processor.process(UUID(operation_id))


@broker.task(
    task_name="developers_hub.infrastructure.recover_server_configurations",
    schedule=[{"interval": 30}],
)
@inject(patch_module=True)
async def recover_customer_server_configurations(
    processor: FromDishka[CustomerVpsConfigurationProcessor | None],
) -> None:
    if processor is not None:
        await processor.recover_due()


@broker.task(task_name=CUSTOMER_TERRAFORM_PLAN)
@inject(patch_module=True)
async def plan_customer_terraform_stack(
    run_id: str,
    processor: FromDishka[TerraformRunProcessor | None],
) -> None:
    if processor is None:
        raise RuntimeError("Customer Terraform execution is disabled or unavailable")
    await processor.process(UUID(run_id), TerraformRunStage.PLAN)


@broker.task(task_name=CUSTOMER_TERRAFORM_APPLY)
@inject(patch_module=True)
async def apply_customer_terraform_stack(
    run_id: str,
    processor: FromDishka[TerraformRunProcessor | None],
) -> None:
    if processor is None:
        raise RuntimeError("Customer Terraform execution is disabled or unavailable")
    await processor.process(UUID(run_id), TerraformRunStage.APPLY)


@broker.task(
    task_name="developers_hub.infrastructure.recover_terraform_runs",
    schedule=[{"interval": 30}],
)
@inject(patch_module=True)
async def recover_customer_terraform_runs(
    processor: FromDishka[TerraformRunProcessor | None],
) -> None:
    if processor is not None:
        await processor.recover_due()
